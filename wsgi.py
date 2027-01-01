"""Точка входа для gunicorn.

Запуск: ``gunicorn -c gunicorn.conf.py wsgi:app``.
Используется systemd-юнитом dlpi.service.
"""

from dlpi_app import create_app

app = create_app()
