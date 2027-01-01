#!/usr/bin/env bash
# Обновление yt-dlp: ждёт, пока очередь пуста, затем ставит свежую версию.
# Запускается вручную, из веб-интерфейса или по cron/systemd-таймеру.
set -euo pipefail

APP_DIR="/opt/dlpi"
VENV="$APP_DIR/venv"

if [ ! -x "$VENV/bin/python" ]; then
    echo "Ошибка: venv не найден в $VENV" >&2
    exit 1
fi

# Путь к базе берём из конфига
DB_PATH=$(cd "$APP_DIR" && "$VENV/bin/python" -c "from dlpi_app.config import load; print(load()['db_path'])")

echo "Ожидание освобождения очереди (БД: $DB_PATH)…"
for i in $(seq 1 120); do  # максимум ~20 минут
    busy=$("$VENV/bin/python" - "$DB_PATH" <<'PY'
import sqlite3, sys
conn = sqlite3.connect(sys.argv[1])
n = conn.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0]
print(n)
PY
)
    if [ "$busy" = "0" ]; then
        break
    fi
    echo "  задач в работе: $busy, ждём 10 с…"
    sleep 10
done

echo "Текущая версия: $("$VENV/bin/yt-dlp" --version 2>/dev/null || echo 'неизвестна')"
"$VENV/bin/pip" install --upgrade yt-dlp
echo "Новая версия: $("$VENV/bin/yt-dlp" --version)"
echo "Готово. Если сервис не подхватил версию — перезапустите: systemctl restart dlpi"