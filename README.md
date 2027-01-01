# DLPI

Лёгкий загрузчик видео и аудио по ссылкам для Raspberry Pi 2B (DietPi).
Вставляете ссылку (YouTube и другие сайты, которые поддерживает yt-dlp),
выбираете видео или аудио — файл кладётся на USB-диск.

## Возможности

- Веб-интерфейс на React 18 + Ant Design 5 (тёмная тема; UMD-бандлы
  раздаются локально, сборка не нужна)
- Очередь: скачивание по одной задаче, задачи переживают перезагрузку
- Каталог загрузок определяется автоматически по диску в `/mnt`
  (fstab/proc/mounts) и меняется через веб-интерфейс
- Видео: 480p / 720p / 1080p / best (H.264 + AAC, mp4, без перекодирования)
- Аудио: mp3 128k или исходный аудиопоток без потерь
- Прогресс, скорость и этап скачивания в реальном времени
- Отмена, повтор, удаление (файл удаляется вместе с задачей)
- Срок хранения файла для каждой ссылки: 1–48 часов; по истечении
  файл автоматически удаляется, задачу можно скачать заново
- Скачивание готовых файлов с Range-поддержкой
- Опциональная авторизация (HTTP Basic)
- Обновление yt-dlp из интерфейса или по таймеру

## Стек

Python 3.9+ · Flask 3 · gunicorn (1 воркер, 4 потока) · SQLite (WAL) ·
yt-dlp через subprocess (легко обновлять отдельно) ·
React 18 + Ant Design 5 (UMD, без сборки)

## Установка на Raspberry Pi

1. Примонтируйте USB-диск (например, в `/mnt/usb`).
2. Скопируйте проект на Pi:

   ```bash
   scp -r dlpi/ dietpi@<IP_пи>:/tmp/dlpi
   ```

3. Запустите установщик (спросит каталог загрузок):

   ```bash
   ssh dietpi@<IP_пи>
   cd /tmp/dlpi
   sudo bash install.sh
   ```

4. Откройте `http://<IP_пи>:8080`.

Установка ставит `python3`, `python3-venv`, `ffmpeg`, создаёт venv в
`/opt/dlpi/venv`, конфиг `/etc/dlpi.toml`, базу `/var/lib/dlpi/jobs.db`
и systemd-сервис `dlpi` с автозапуском.

## Конфигурация — /etc/dlpi.toml

| ключ | по умолчанию | описание |
|------|--------------|----------|
| `listen` | `0.0.0.0` | адрес для прослушивания |
| `port` | `8080` | порт |
| `download_dir` | `/mnt/usb/downloads` | каталог загрузок (создаст `video/` и `audio/`); если диск не примонтирован — ищется автоматически среди дисков в `/mnt` |
| `db_path` | `/var/lib/dlpi/jobs.db` | база данных очереди |
| `username` / `password` | пусто | авторизация; пусто = без пароля |
| `embed_metadata` | `true` | встраивать метаданные в файлы (нужен ffmpeg) |
| `cookies_file` | пусто | cookies.txt для сайтов с ограничениями |
| `yt_dlp_path` | пусто | путь к yt-dlp; пусто = из venv |

После правки конфига: `sudo systemctl restart dlpi`.

## Настройки хранения через веб

В интерфейсе кнопка «⚙ Настройки хранения»:

- показывает текущий каталог загрузок и источник пути;
- предлагает диски, найденные в `/etc/fstab` (состояние «смонтирован /
  не смонтирован», доступность на запись) — нажмите, чтобы подставить путь;
- принимает свой абсолютный путь; кнопка «Сохранить».

Выбранный путь хранится в базе данных (переживает перезагрузку сервиса)
и применяется сразу — следующие задачи скачаются в новый каталог.
Если диск примонтирован заново, автоматически находится и без настроек.

## Обновление yt-dlp

- Кнопка «Обновить yt-dlp» в веб-интерфейсе (ждёт, пока очередь опустеет),
- или вручную: `sudo /opt/dlpi/update-ytdlp.sh`,
- или еженедельный таймер:

  ```ini
  # /etc/systemd/system/dlpi-ytdlp-update.service
  [Unit]
  Description=Обновление yt-dlp для DLPI

  [Service]
  Type=oneshot
  ExecStart=/opt/dlpi/update-ytdlp.sh
  ```

  ```ini
  # /etc/systemd/system/dlpi-ytdlp-update.timer
  [Unit]
  Description=Еженедельное обновление yt-dlp

  [Timer]
  OnCalendar=weekly
  Persistent=true

  [Install]
  WantedBy=timers.target
  ```

  ```bash
  sudo systemctl daemon-reload
  sudo systemctl enable --now dlpi-ytdlp-update.timer
  ```

## Разработка

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt -r requirements-dev.txt
.venv/bin/ruff check .        # линтер
.venv/bin/pytest tests/ -v    # интеграционные тесты (без сети, yt-dlp заглушка)
```

Браузерная проверка фронтенда (опционально, нужен playwright):

```bash
.venv/bin/pip install playwright && .venv/bin/playwright install chromium
# запустите сервис на 127.0.0.1:8123 (testdata/dlpi-dev.toml) и:
.venv/bin/python tests/ui_check.py
```

Запуск локально с заглушкой:

```bash
DLPI_CONFIG=dlpi.toml .venv/bin/python -c "from dlpi_app import create_app; create_app().run(8080)"
```

## Структура

```
dlpi_app/
  __init__.py    фабрика приложения, авторизация, JSON-ошибки
  api.py         REST API (Blueprint /api)
  config.py      загрузка TOML (tomllib + запасной парсер для Python < 3.11)
  db.py          SQLite: очередь, история задач и настройки
  mounts.py      поиск дисков в /mnt по fstab/proc/mounts
  worker.py      фоновый воркер: subprocess yt-dlp, прогресс, отмена
  templates/     HTML-оболочка (точка монтирования React)
  static/        app.js (React + Ant Design), style.css,
                 vendor/ — UMD-бандлы React/ReactDOM/antd/icons/dayjs/htm
wsgi.py          точка входа gunicorn
tests/           pytest + заглушка yt-dlp + ui_check.py (playwright)
install.sh       установка на Pi
update-ytdlp.sh  безопасное обновление yt-dlp
```

## API

| метод | путь | описание |
|-------|------|----------|
| GET | `/api/health` | состояние, версия yt-dlp, счётчики |
| GET | `/api/settings` | каталог загрузок, источник, диски из fstab |
| POST | `/api/settings` | сменить каталог загрузок |
| GET | `/api/jobs` | список задач (последние 200) |
| POST | `/api/jobs` | добавить: `{url, mode, quality?, audio_format?}` |
| GET | `/api/jobs/<id>` | задача с прогрессом |
| POST | `/api/jobs/<id>/cancel` | отменить |
| POST | `/api/jobs/<id>/retry` | повторить (error/cancelled) |
| DELETE | `/api/jobs/<id>` | удалить (`?delete_file=0` — оставить файл) |
| GET | `/api/files/<id>/download` | скачать готовый файл |
| POST | `/api/ytdlp/update` | запустить обновление yt-dlp |