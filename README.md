# Автоматический IPTV-плейлист (M3U + EPG)

Репозиторий автоматически собирает, проверяет и обновляет IPTV-плейлист `playlist.m3u` с украинскими и российскими телеканалами, подтягивает телепрограмму в `epg.xml.gz` и сохраняет список ненайденных каналов в `report.txt`.

## Структура репозитория

- `update_playlist.py` — Python-скрипт сборки и параллельной проверки потоков (не требует сторонних библиотек).
- `sources.txt` — список публичных M3U/M3U8-источников (можно добавлять свои ссылки).
- `channels.json` — список нужных каналов, групп и вариантов названий (UA / RU / EN).
- `.github/workflows/update.yml` — GitHub Actions (запуск 2 раза в день и вручную по кнопке).
- `playlist.m3u` — готовый рабочий плейлист.
- `epg.xml.gz` — телепрограмма (EPG) из источников `iptv-org`.
- `report.txt` — отчёт по каналам, для которых не нашлось рабочих потоков.

---

## Пошаговая инструкция (простыми словами)

### Шаг 1. Создайте репозиторий на GitHub
1. Зайдите на [github.com](https://github.com) и войдите в свой аккаунт.
2. В правом верхнем углу нажмите **`+`** → **`New repository`**.
3. Введите название репозитория, например `iptv-playlist`.
4. Оставьте тип **Public** (публичный), чтобы ссылка на плейлист работала без пароля в Nuvio One.
5. Нажмите **`Create repository`**.

### Шаг 2. Залейте файлы в репозиторий
**Вариант А — через браузер (самый простой):**
1. На странице нового пустого репозитория нажмите ссылку **`uploading an existing file`**.
2. Откройте папку с проектом у себя на компьютере (`iptv-playlist`).
3. Перетащите в окно браузера все файлы (`update_playlist.py`, `sources.txt`, `channels.json`, `playlist.m3u`, `epg.xml.gz`, `report.txt`, `README.md`, `.gitignore`) **и папку `.github`**.
   > **Важно:** в Windows папка `.github` начинается с точки — убедитесь, что она тоже загрузилась (внутри неё лежит `.github/workflows/update.yml`).
4. Убедитесь, что внизу выбрана ветка `main`, и нажмите зелёную кнопку **`Commit changes`**.

**Вариант Б — через Git в терминале:**
```bash
git init -b main
git add .
git commit -m "Initial IPTV playlist setup"
git remote add origin https://github.com/Alex-200111/iptv-playlist.git
git push -u origin main
```

### Шаг 3. Включите GitHub Actions и права на запись
1. Откройте ваш репозиторий на GitHub → вкладка **`Settings`** (сверху справа).
2. В левом меню выберите **`Actions`** → **`General`**.
3. Пролистайте вниз до раздела **`Workflow permissions`**.
4. Выберите **`Read and write permissions`** и нажмите **`Save`**.
5. Перейдите во вкладку **`Actions`** (вверху репозитория). Если появится кнопка с предложением включить workflows — нажмите **`I understand my workflows, go ahead and enable them`**.

### Шаг 4. Запустите обновление первый раз вручную
1. Откройте вкладку **`Actions`** в вашем репозитории.
2. Слева выберите **`Update IPTV Playlist`**.
3. Справа нажмите кнопку **`Run workflow`** → зелёную кнопку **`Run workflow`**.
4. Подождите ~1 минуту, пока статус станет зелёным (`✓`). После этого файлы `playlist.m3u`, `epg.xml.gz` и `report.txt` обновятся автоматически, а дальше будут обновляться сами два раза в день.

### Шаг 5. Какую ссылку вставить в Nuvio One
Откройте **Nuvio One** → **Настройки** → **Live TV** → **M3U** и вставьте постоянную ссылку:

```text
https://raw.githubusercontent.com/Alex-200111/iptv-playlist/main/playlist.m3u
```

Телепрограмма (`epg.xml.gz`) уже прописана в шапке плейлиста (`url-tvg`) и подтянется автоматически. Если плеер попросит ссылку на EPG отдельно, вставьте:

```text
https://raw.githubusercontent.com/Alex-200111/iptv-playlist/main/epg.xml.gz
```
