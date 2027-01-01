"""Точка входа для gunicorn: gunicorn -c gunicorn.conf.py wsgi:app"""

from dlpi_app import create_app

app = create_app()
