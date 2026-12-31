#!/usr/bin/env python3
"""
Скрипт для автоматической сборки, проверки и обновления IPTV-плейлиста (playlist.m3u),
телепрограммы (epg.xml.gz) и отчёта о ненайденных каналах (report.txt).
"""

from __future__ import annotations

import concurrent.futures
import gzip
import json
import os
import re
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

BASE_DIR = Path(__file__).resolve().parent
SOURCES_FILE = BASE_DIR / "sources.txt"
CHANNELS_FILE = BASE_DIR / "channels.json"
PLAYLIST_FILE = BASE_DIR / "playlist.m3u"
EPG_FILE = BASE_DIR / "epg.xml.gz"
REPORT_FILE = BASE_DIR / "report.txt"

REQUEST_TIMEOUT = 8
MAX_WORKERS = 30
DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/125.0.0.0 Safari/537.36"
)

SSL_CONTEXT = ssl.create_default_context()
SSL_CONTEXT.check_hostname = False
SSL_CONTEXT.verify_mode = ssl.CERT_NONE


@dataclass
class StreamItem:
    url: str
    raw_name: str
    tvg_id: str = ""
    tvg_logo: str = ""
    group_title: str = ""
    user_agent: str = ""
    referer: str = ""
    source_url: str = ""
    res_height: int = 0
    bandwidth: int = 0
    name_quality: int = 0


@dataclass
class ChannelConfig:
    name: str
    group: str
    tvg_ids: List[str] = field(default_factory=list)
    aliases: List[str] = field(default_factory=list)


def normalize_name(name: str) -> str:
    """Нормализует название канала для нечувствительного к регистру и тегам сравнения."""
    s = name.strip().lower()
    # Удаляем содержимое в круглых и квадратных скобках: (1080p), [Geo-blocked], [Not 24/7]
    s = re.sub(r"\([^)]*\)", " ", s)
    s = re.sub(r"\[[^\]]*\]", " ", s)
    # Унифицируем тире и подчёркивания
    s = s.replace("—", " ").replace("–", " ").replace("_", " ")
    s = re.sub(r"\s+", " ", s).strip()
    # Убираем хвостовые пометки качества/региона
    trailing_tags = {
        "hd", "fhd", "uhd", "4k", "sd", "hq",
        "1080p", "720p", "576p", "480p", "360p",
        "ua", "ru", "ukr", "rus",
    }
    parts = s.split()
    while len(parts) > 1 and parts[-1] in trailing_tags:
        parts.pop()
    s = " ".join(parts)
    # Нормализуем пробелы вокруг плюса только в конце, сохраняя 1+1, 2+2, super+
    s = re.sub(r"\s+\+$", "+", s)
    return s.strip()


def infer_name_quality(name: str) -> int:
    """Извлекает подсказку качества из названия потока."""
    low = name.lower()
    if "4k" in low or "2160" in low or "uhd" in low:
        return 2160
    if "1080" in low or "fhd" in low or "full hd" in low:
        return 1080
    if "720" in low or re.search(r"\bhd\b", low):
        return 720
    if "576" in low:
        return 576
    if "480" in low:
        return 480
    if "360" in low:
        return 360
    return 0


def parse_extinf_attrs(extinf_line: str) -> Tuple[Dict[str, str], str]:
    """Разбирает атрибуты и отображаемое имя из строки #EXTINF."""
    # Разделяем по последней запятой вне кавычек
    in_quotes = False
    comma_idx = -1
    for i, ch in enumerate(extinf_line):
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == "," and not in_quotes:
            comma_idx = i
    if comma_idx != -1:
        header = extinf_line[:comma_idx]
        display_name = extinf_line[comma_idx + 1:].strip()
    else:
        header = extinf_line
        display_name = ""

    attrs: Dict[str, str] = {}
    for match in re.finditer(r'([a-zA-Z0-9_-]+)="([^"]*)"', header):
        attrs[match.group(1).lower()] = match.group(2).strip()
    return attrs, display_name


def parse_pipe_headers(url: str) -> Tuple[str, str, str]:
    """Извлекает User-Agent и Referer из URL формата url|User-Agent=...&Referer=..."""
    if "|" not in url:
        return url, "", ""
    base_url, header_part = url.split("|", 1)
    ua = ""
    ref = ""
    for pair in header_part.split("&"):
        if "=" not in pair:
            continue
        k, v = pair.split("=", 1)
        kl = k.strip().lower()
        val = urllib.parse.unquote(v.strip())
        if kl == "user-agent":
            ua = val
        elif kl in ("referer", "referrer"):
            ref = val
    return base_url.strip(), ua, ref


def parse_m3u_content(content: str, source_url: str = "") -> List[StreamItem]:
    """Парсит текст M3U/M3U8 плейлиста в список StreamItem."""
    items: List[StreamItem] = []
    lines = content.splitlines()
    current_attrs: Optional[Dict[str, str]] = None
    current_name = ""
    current_ua = ""
    current_ref = ""

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#EXTINF:"):
            current_attrs, current_name = parse_extinf_attrs(line)
            current_ua = current_attrs.get("http-user-agent", "")
            current_ref = current_attrs.get("http-referrer", "") or current_attrs.get("http-referer", "")
        elif line.startswith("#EXTVLCOPT:"):
            opt = line[len("#EXTVLCOPT:"):].strip()
            low_opt = opt.lower()
            if low_opt.startswith("http-user-agent="):
                current_ua = opt.split("=", 1)[1].strip()
            elif low_opt.startswith("http-referrer=") or low_opt.startswith("http-referer="):
                current_ref = opt.split("=", 1)[1].strip()
        elif line.startswith("#KODIPROP:inputstream.adaptive.stream_headers="):
            hdr = line.split("=", 1)[1].strip()
            for pair in hdr.split("&"):
                if "=" in pair:
                    k, v = pair.split("=", 1)
                    if k.strip().lower() == "user-agent":
                        current_ua = urllib.parse.unquote(v.strip())
                    elif k.strip().lower() in ("referer", "referrer"):
                        current_ref = urllib.parse.unquote(v.strip())
        elif line.startswith("#"):
            continue
        else:
            if current_attrs is not None and (line.startswith("http://") or line.startswith("https://")):
                clean_url, pipe_ua, pipe_ref = parse_pipe_headers(line)
                ua = current_ua or pipe_ua
                ref = current_ref or pipe_ref
                items.append(
                    StreamItem(
                        url=clean_url,
                        raw_name=current_name,
                        tvg_id=current_attrs.get("tvg-id", ""),
                        tvg_logo=current_attrs.get("tvg-logo", ""),
                        group_title=current_attrs.get("group-title", ""),
                        user_agent=ua,
                        referer=ref,
                        source_url=source_url,
                        name_quality=infer_name_quality(current_name),
                    )
                )
            current_attrs = None
            current_name = ""
            current_ua = ""
            current_ref = ""
    return items


def fetch_text(url: str, timeout: int = 15) -> Optional[str]:
    """Скачивает текстовый файл по URL."""
    req = urllib.request.Request(url, headers={"User-Agent": DEFAULT_UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=SSL_CONTEXT) as resp:
            if resp.status != 200:
                return None
            data = resp.read()
            return data.decode("utf-8", errors="replace")
    except Exception as exc:
        print(f"[WARN] Не удалось скачать {url}: {exc}")
        return None


def _fetch_url_head(url: str, headers: Dict[str, str], max_bytes: int = 16384) -> Tuple[int, str, bytes]:
    """Выполняет GET-запрос и возвращает (status, content_type, first_bytes)."""
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT, context=SSL_CONTEXT) as resp:
        ct = (resp.headers.get("Content-Type") or "").lower()
        chunk = resp.read(max_bytes)
        return resp.status, ct, chunk


def _extract_first_hls_child(m3u8_text: str, base_url: str, is_master: bool) -> Optional[str]:
    """Извлекает URL первого варианта (из master) или первого сегмента (из media)."""
    lines = [ln.strip() for ln in m3u8_text.splitlines() if ln.strip()]
    for i, ln in enumerate(lines):
        if is_master and ln.startswith("#EXT-X-STREAM-INF"):
            for nxt in lines[i + 1:]:
                if not nxt.startswith("#"):
                    return urllib.parse.urljoin(base_url, nxt)
        elif not is_master and ln.startswith("#EXTINF"):
            for nxt in lines[i + 1:]:
                if not nxt.startswith("#"):
                    return urllib.parse.urljoin(base_url, nxt)
    return None


def check_stream(item: StreamItem) -> Optional[StreamItem]:
    """Проверяет работоспособность потока: HTTP 200, валидный M3U8 без заглушек и доступный сегмент."""
    low_url = item.url.lower()
    if "uspeh.my" in low_url or "hls.tv" in low_url:
        return None

    headers = {"User-Agent": item.user_agent or DEFAULT_UA}
    if item.referer:
        headers["Referer"] = item.referer

    try:
        status, content_type, chunk = _fetch_url_head(item.url, headers)
        if status != 200 or not chunk:
            return None

        text_sample = chunk.decode("utf-8", errors="ignore")
        if "#EXTM3U" in text_sample:
            low_sample = text_sample.lower()
            stub_markers = (
                "/stub_",
                "token.ts",
                "error.ts",
                "offline.ts",
                "stub.ts",
                "no_signal",
                "nosignal",
            )
            if any(marker in low_sample for marker in stub_markers):
                return None

            max_h = 0
            max_bw = 0
            for m in re.finditer(r"RESOLUTION=\d+x(\d+)", text_sample):
                max_h = max(max_h, int(m.group(1)))
            for m in re.finditer(r"BANDWIDTH=(\d+)", text_sample):
                max_bw = max(max_bw, int(m.group(1)))

            is_master = "#EXT-X-STREAM-INF" in text_sample
            media_text = text_sample
            media_base = item.url

            if is_master:
                child_url = _extract_first_hls_child(text_sample, item.url, is_master=True)
                if not child_url:
                    return None
                c_status, _, c_chunk = _fetch_url_head(child_url, headers)
                if c_status != 200 or not c_chunk:
                    return None
                media_text = c_chunk.decode("utf-8", errors="ignore")
                media_base = child_url
                if "#EXTM3U" not in media_text or any(m in media_text.lower() for m in stub_markers):
                    return None

            seg_url = _extract_first_hls_child(media_text, media_base, is_master=False)
            if seg_url:
                s_status, _, s_chunk = _fetch_url_head(seg_url, headers, max_bytes=512)
                if s_status != 200 or not s_chunk:
                    return None
            elif not (
                "#EXT-X-TARGETDURATION" in media_text
                or ".ts" in media_text.lower()
                or ".m4s" in media_text.lower()
            ):
                return None

            item.res_height = max_h
            item.bandwidth = max_bw
            return item

        # Проверка прямых видеопотоков (MPEG-TS, FLV, MP4)
        is_ts = chunk[0] == 0x47 and (len(chunk) < 189 or chunk[188] == 0x47)
        is_flv = chunk.startswith(b"FLV")
        is_mp4 = b"ftyp" in chunk[:32]
        is_video_ct = any(
            vt in content_type
            for vt in ("video/", "application/vnd.apple.mpegurl", "application/x-mpegurl", "application/octet-stream")
        )
        if is_ts or is_flv or is_mp4 or (is_video_ct and b"<html" not in chunk[:512].lower()):
            return item

        return None
    except Exception:
        return None


def load_sources() -> List[str]:
    """Читает список URL источников из sources.txt."""
    if not SOURCES_FILE.exists():
        return []
    urls: List[str] = []
    for line in SOURCES_FILE.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if s and not s.startswith("#"):
            urls.append(s)
    return urls


def load_channels_config() -> Tuple[List[str], List[ChannelConfig], Dict[str, int], Dict[str, int]]:
    """Загружает channels.json и строит словари поиска по tvg-id и алиасам."""
    data = json.loads(CHANNELS_FILE.read_text(encoding="utf-8"))
    epg_sources: List[str] = data.get("epg_sources", [])
    channels: List[ChannelConfig] = []
    tvg_map: Dict[str, int] = {}
    alias_map: Dict[str, int] = {}

    for idx, ch in enumerate(data.get("channels", [])):
        cfg = ChannelConfig(
            name=ch["name"],
            group=ch["group"],
            tvg_ids=ch.get("tvg_ids", []),
            aliases=ch.get("aliases", []),
        )
        channels.append(cfg)
        for tid in cfg.tvg_ids:
            low_tid = tid.strip().lower()
            tvg_map[low_tid] = idx
            tvg_map[low_tid.split("@")[0]] = idx
        alias_map[normalize_name(cfg.name)] = idx
        for al in cfg.aliases:
            alias_map[normalize_name(al)] = idx

    return epg_sources, channels, tvg_map, alias_map


def match_channel(item: StreamItem, tvg_map: Dict[str, int], alias_map: Dict[str, int]) -> Optional[int]:
    """Находит индекс целевого канала по tvg-id или названию."""
    if item.tvg_id:
        tid = item.tvg_id.strip().lower()
        if tid in tvg_map:
            return tvg_map[tid]
        base_tid = tid.split("@")[0]
        if base_tid in tvg_map:
            return tvg_map[base_tid]

    norm = normalize_name(item.raw_name)
    if norm in alias_map:
        return alias_map[norm]
    return None


def load_previous_playlist(alias_map: Dict[str, int], tvg_map: Dict[str, int]) -> Dict[int, List[StreamItem]]:
    """Загружает потоки из прошлого playlist.m3u для фолбэка."""
    prev: Dict[int, List[StreamItem]] = {}
    if not PLAYLIST_FILE.exists():
        return prev
    try:
        content = PLAYLIST_FILE.read_text(encoding="utf-8")
        for item in parse_m3u_content(content, source_url="previous"):
            low_u = item.url.lower()
            if "hls.tv" in low_u or "uspeh.my" in low_u or "/udp/" in low_u:
                continue
            idx = match_channel(item, tvg_map, alias_map)
            if idx is not None:
                prev.setdefault(idx, []).append(item)
    except Exception as exc:
        print(f"[WARN] Не удалось прочитать прошлый playlist.m3u: {exc}")
    return prev


def quality_sort_key(item: StreamItem) -> Tuple[int, int, int, int, int, int, int]:
    """Ключ сортировки: сначала чистые HLS-потоки без токенов и udpxy, затем HTTPS и качество."""
    low_url = item.url.lower()
    is_token_free = 0 if any(
        bad in low_url for bad in ("token=", "uspeh.my", "hls.tv", "ott.blue", "ott.pink")
    ) else 1
    is_hls = 0 if "/udp/" in low_url else 1
    return (
        is_token_free,
        is_hls,
        1 if item.url.startswith("https://") else 0,
        item.res_height,
        item.name_quality,
        item.bandwidth,
        1 if item.tvg_logo else 0,
    )


def get_epg_public_url() -> str:
    """Формирует публичную ссылку на epg.xml.gz для заголовка url-tvg."""
    env_url = os.environ.get("PLAYLIST_EPG_URL", "").strip()
    if env_url:
        return env_url
    gh_repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if gh_repo:
        return f"https://raw.githubusercontent.com/{gh_repo}/main/epg.xml.gz"
    return "https://raw.githubusercontent.com/USERNAME/REPO/main/epg.xml.gz"


def update_epg(epg_sources: List[str]) -> bool:
    """Скачивает EPG из открытых источников iptv-org и объединяет в epg.xml.gz."""
    if not epg_sources:
        return False

    merged_root = ET.Element("tv", {"generator-info-name": "iptv-playlist-builder"})
    seen_channels = set()
    added_any = False

    for url in epg_sources:
        print(f"[INFO] Скачивание EPG: {url}")
        req = urllib.request.Request(url, headers={"User-Agent": DEFAULT_UA})
        try:
            with urllib.request.urlopen(req, timeout=30, context=SSL_CONTEXT) as resp:
                if resp.status != 200:
                    continue
                raw = resp.read()
                if url.endswith(".gz") or raw[:2] == b"\x1f\x8b":
                    xml_bytes = gzip.decompress(raw)
                else:
                    xml_bytes = raw
                root = ET.fromstring(xml_bytes)
                for elem in root:
                    if elem.tag == "channel":
                        cid = elem.attrib.get("id", "")
                        if cid and cid not in seen_channels:
                            seen_channels.add(cid)
                            merged_root.append(elem)
                    elif elem.tag == "programme":
                        merged_root.append(elem)
                added_any = True
        except Exception as exc:
            print(f"[WARN] Ошибка загрузки EPG {url}: {exc}")

    if not added_any:
        print("[WARN] Не удалось обновить EPG; оставляем существующий файл, если он есть.")
        return False

    xml_out = ET.tostring(merged_root, encoding="utf-8", xml_declaration=True)
    with gzip.open(EPG_FILE, "wb", compresslevel=6) as gz:
        gz.write(xml_out)
    print(f"[OK] EPG сохранён в {EPG_FILE.name} ({EPG_FILE.stat().st_size // 1024} КБ)")
    return True


def main() -> int:
    sources = load_sources()
    if not sources:
        print("[ERROR] В sources.txt нет источников!")
        return 1

    epg_sources, channels, tvg_map, alias_map = load_channels_config()
    prev_streams = load_previous_playlist(alias_map, tvg_map)

    # 1. Скачиваем и парсим все источники
    all_raw_items: List[StreamItem] = []
    successful_sources = 0
    for src in sources:
        print(f"[INFO] Загрузка источника: {src}")
        txt = fetch_text(src)
        if txt and "#EXTM3U" in txt:
            parsed = parse_m3u_content(txt, source_url=src)
            print(f"       Найдено потоков: {len(parsed)}")
            all_raw_items.extend(parsed)
            successful_sources += 1
        else:
            print(f"       Источник недоступен или пуст.")

    if successful_sources == 0 or not all_raw_items:
        print("[ERROR] Все источники недоступны! Рабочий playlist.m3u не перезаписан.")
        return 1

    # 2. Фильтруем только нужные каналы и убираем дубли одинаковых URL
    candidates_by_url: Dict[str, Tuple[int, StreamItem]] = {}
    for item in all_raw_items:
        idx = match_channel(item, tvg_map, alias_map)
        if idx is None:
            continue
        if item.url not in candidates_by_url:
            candidates_by_url[item.url] = (idx, item)
        else:
            # Дополняем метаданные, если у дубля есть логотип или tvg-id
            existing_idx, existing = candidates_by_url[item.url]
            if not existing.tvg_logo and item.tvg_logo:
                existing.tvg_logo = item.tvg_logo
            if not existing.tvg_id and item.tvg_id:
                existing.tvg_id = item.tvg_id
            if not existing.user_agent and item.user_agent:
                existing.user_agent = item.user_agent
            if not existing.referer and item.referer:
                existing.referer = item.referer

    print(f"[INFO] Отобрано уникальных потоков по вашему списку: {len(candidates_by_url)}")
    print(f"[INFO] Запуск параллельной проверки (потоков: {MAX_WORKERS}, таймаут: {REQUEST_TIMEOUT}с)...")

    # 3. Параллельная проверка потоков
    live_by_channel: Dict[int, List[StreamItem]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        future_map = {
            executor.submit(check_stream, item): idx
            for idx, item in candidates_by_url.values()
        }
        for future in concurrent.futures.as_completed(future_map):
            idx = future_map[future]
            res = future.result()
            if res is not None:
                live_by_channel.setdefault(idx, []).append(res)

    # 4. Сборка итогового плейлиста с фолбэком на старые потоки
    epg_url = get_epg_public_url()
    output_lines: List[str] = [f'#EXTM3U url-tvg="{epg_url}"']
    missing_channels: List[str] = []
    fallback_used: List[str] = []
    total_written_streams = 0
    working_channels_count = 0

    for idx, cfg in enumerate(channels):
        streams = live_by_channel.get(idx, [])
        if streams:
            streams.sort(key=quality_sort_key, reverse=True)
            working_channels_count += 1
        elif idx in prev_streams and prev_streams[idx]:
            streams = prev_streams[idx]
            missing_channels.append(cfg.name)
            fallback_used.append(cfg.name)
            working_channels_count += 1
        else:
            missing_channels.append(cfg.name)
            continue

        # Единый tvg-id и логотип для всех потоков одного канала
        chosen_tvg_id = next((s.tvg_id for s in streams if s.tvg_id), "")
        if not chosen_tvg_id and cfg.tvg_ids:
            chosen_tvg_id = cfg.tvg_ids[0]
        chosen_logo = next((s.tvg_logo for s in streams if s.tvg_logo and s.tvg_logo.startswith("https://")), "")
        if not chosen_logo:
            chosen_logo = next((s.tvg_logo for s in streams if s.tvg_logo), "")

        # Оставляем только один лучший рабочий поток на канал, чтобы каналы не дублировались в плеере
        best = streams[0]
        extinf = (
            f'#EXTINF:-1 tvg-id="{chosen_tvg_id}" '
            f'tvg-logo="{chosen_logo}" '
            f'group-title="{cfg.group}",{cfg.name}'
        )
        output_lines.append(extinf)
        if best.user_agent:
            output_lines.append(f"#EXTVLCOPT:http-user-agent={best.user_agent}")
        if best.referer:
            output_lines.append(f"#EXTVLCOPT:http-referrer={best.referer}")
        output_lines.append(best.url)
        total_written_streams += 1

    if total_written_streams == 0:
        print("[ERROR] Ни одного рабочего потока не найдено! Существующий playlist.m3u не перезаписан.")
        return 1

    PLAYLIST_FILE.write_text("\n".join(output_lines) + "\n", encoding="utf-8")
    print(f"[OK] Записан {PLAYLIST_FILE.name}: каналов {working_channels_count}/{len(channels)}, потоков {total_written_streams}")

    # 5. Запись report.txt
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    report_lines = [
        f"Отчёт проверки каналов ({now_str})",
        f"Всего каналов в списке: {len(channels)}",
        f"Каналов с новыми рабочими потоками: {len(live_by_channel)}",
        f"Каналов без новых рабочих потоков: {len(missing_channels)}",
        "",
    ]
    if missing_channels:
        report_lines.append("Список каналов без новых рабочих потоков:")
        for name in missing_channels:
            suffix = " (оставлены старые потоки из прошлого запуска)" if name in fallback_used else ""
            report_lines.append(f"- {name}{suffix}")
    else:
        report_lines.append("Все каналы из списка имеют рабочие потоки!")

    REPORT_FILE.write_text("\n".join(report_lines) + "\n", encoding="utf-8")
    print(f"[OK] Отчёт сохранён в {REPORT_FILE.name}")

    # 6. Обновление EPG
    update_epg(epg_sources)
    return 0


if __name__ == "__main__":
    sys.exit(main())
