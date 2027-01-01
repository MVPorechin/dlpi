#!/usr/bin/env python3
"""Заглушка yt-dlp для локальных тестов без сети.

Эмулирует формат вывода, который ожидает worker.py:
строки DLID|, DLTITLE|, DLPROG|, DLFILE| и создаёт файл по маске из -o.

Управляется переменными окружения:
  STUB_FAIL=1    — завершиться с ошибкой (для теста обработки ошибок)
  STUB_SLEEP=N   — медленно эмулировать загрузку N секунд (для теста отмены)
"""

import os
import sys
import time
import zlib


def main():
    argv = sys.argv[1:]

    # yt-dlp --version: просто версия, без симуляции загрузки
    if "--version" in argv:
        print("2025.01.01 (stub)")
        sys.exit(0)

    url = argv[-1] if argv and not argv[-1].startswith("-") else ""

    dest_dir = "."
    if "-o" in argv:
        i = argv.index("-o")
        if i + 1 < len(argv):
            dest_dir = os.path.dirname(argv[i + 1]) or "."

    vid = f"stub{zlib.crc32(url.encode()) % 1000000:06d}"
    title = f"Тестовое видео {vid}"
    path = os.path.join(dest_dir, f"{title} [{vid}].mp4")

    def emit(line):
        print(line, flush=True)

    emit(f"DLID|{vid}")
    emit(f"DLTITLE|{title}")
    time.sleep(0.2)

    if os.environ.get("STUB_FAIL"):
        emit("ERROR: stub: искусственная ошибка для теста")
        sys.exit(1)

    total = 10_000_000
    steps = 6
    sleep_total = float(os.environ.get("STUB_SLEEP", "0"))
    per_step = sleep_total / steps if sleep_total else 0.15
    for i in range(1, steps + 1):
        downloaded = int(total * i / steps)
        speed = 1_500_000.0
        eta = max(0.0, (total - downloaded) / speed)
        emit(f"DLPROG|{downloaded}|{total}|{speed}|{eta}")
        time.sleep(per_step)

    emit(f'[Merger] Merging formats into "{path}"')
    time.sleep(0.2)
    with open(path, "wb") as f:
        f.write(b"stub-video-content\n" * 100)
    emit(f"DLFILE|{path}")
    sys.exit(0)


if __name__ == "__main__":
    main()
