#!/usr/bin/env bash
# Установка DLPI на Raspberry Pi (DietPi/Debian). Запускать с sudo:
#   sudo bash install.sh
set -euo pipefail

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="/opt/dlpi"
CONFIG_FILE="/etc/dlpi.toml"

if [ "$(id -u)" -ne 0 ]; then
    echo "Запустите с sudo: sudo bash install.sh" >&2
    exit 1
fi

echo "==> 1/6 Пакеты (python3, venv, ffmpeg)"
apt-get update -qq
apt-get install -y python3 python3-venv ffmpeg

echo "==> 2/6 Копирование в $APP_DIR"
mkdir -p "$APP_DIR"
for f in dlpi_app wsgi.py gunicorn.conf.py requirements.txt \
         dlpi.toml dlpi.service update-ytdlp.sh; do
    cp -r "$SRC_DIR/$f" "$APP_DIR/"
done
find "$APP_DIR" -name '__pycache__' -type d -exec rm -rf {} + 2>/dev/null || true

echo "==> 3/6 Пользователь сервиса"
SERVICE_USER="dietpi"
if ! id -u "$SERVICE_USER" >/dev/null 2>&1; then
    SERVICE_USER="root"
    echo "  пользователь dietpi не найден, сервис будет работать от root"
fi
sed -i "s/^User=.*/User=$SERVICE_USER/" "$APP_DIR/dlpi.service"

echo "==> 4/6 Каталог базы данных"
mkdir -p /var/lib/dlpi
chown -R "$SERVICE_USER:$SERVICE_USER" /var/lib/dlpi

echo "==> 5/6 Конфигурация $CONFIG_FILE"
if [ -f "$CONFIG_FILE" ]; then
    echo "  конфиг уже существует, пропускаю"
else
    # автопоиск записного диска в /mnt (как делает веб-интерфейс)
    DETECTED_DIR="$(python3 - <<'PY'
import os

try:
    with open("/proc/mounts", encoding="utf-8") as f:
        for line in f:
            fields = line.split()
            if len(fields) < 3:
                continue
            mp = fields[1].replace("\\040", " ")
            if mp.startswith("/mnt/") and os.access(mp, os.W_OK | os.X_OK):
                print(os.path.join(mp, "downloads"))
                break
except OSError:
    pass
PY
)"
    DEFAULT_DOWNLOAD_DIR="${DETECTED_DIR:-/mnt/usb/downloads}"
    read -rp "Куда скачивать файлы (USB-диск)? [$DEFAULT_DOWNLOAD_DIR] " DOWNLOAD_DIR
    DOWNLOAD_DIR="${DOWNLOAD_DIR:-$DEFAULT_DOWNLOAD_DIR}"
    if [ ! -d "$(dirname "$DOWNLOAD_DIR")" ]; then
        echo "  ВНИМАНИЕ: родительского каталога $(dirname "$DOWNLOAD_DIR") нет —"
        echo "  возможно, диск не примонтирован. Каталог будет создан на SD-карте."
        read -rp "  Всё равно создать $DOWNLOAD_DIR? [y/N] " CONFIRM
        if [ "$CONFIRM" != "y" ] && [ "$CONFIRM" != "Y" ]; then
            echo "  Прервано. Примонтируйте диск и запустите install.sh заново." >&2
            exit 1
        fi
    fi
    mkdir -p "$DOWNLOAD_DIR/video" "$DOWNLOAD_DIR/audio"
    chown -R "$SERVICE_USER:$SERVICE_USER" "$DOWNLOAD_DIR"
    sed -e "s|^download_dir = .*|download_dir = \"$DOWNLOAD_DIR\"|" \
        "$APP_DIR/dlpi.toml" > "$CONFIG_FILE"
    echo "  создан $CONFIG_FILE (каталог загрузок: $DOWNLOAD_DIR)"
fi

echo "==> 6/6 Python-окружение и systemd"
if [ ! -x "$APP_DIR/venv/bin/python" ]; then
    python3 -m venv "$APP_DIR/venv"
fi
"$APP_DIR/venv/bin/pip" install --upgrade pip --quiet
"$APP_DIR/venv/bin/pip" install -r "$APP_DIR/requirements.txt"

cp "$APP_DIR/dlpi.service" /etc/systemd/system/dlpi.service
systemctl daemon-reload
systemctl enable dlpi
systemctl restart dlpi

PORT=$(grep -E '^port' "$CONFIG_FILE" | sed 's/[^0-9]//g')
echo
echo "Готово! Веб-интерфейс: http://$(hostname -I | awk '{print $1}'):${PORT:-8080}"
echo "Статус:  systemctl status dlpi"
echo "Логи:    journalctl -u dlpi -f"