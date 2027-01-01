"""Конфигурация gunicorn: bind из конфига, 1 воркер (Pi 2B, 1 ГБ RAM).

Важно: не называем переменные верхнего уровня как настройки gunicorn
(например, ``config`` — это встроенная настройка gunicorn 23+).
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _load_bind() -> str:
    """Читает адрес и порт из конфига DLPI.

    Returns:
        Строка ``host:port`` для настройки gunicorn bind.
    """
    from dlpi_app import config

    cfg = config.load()
    return f"{cfg['listen']}:{cfg['port']}"


bind = _load_bind()
workers = 1
threads = 4
timeout = 120
accesslog = "-"
errorlog = "-"
