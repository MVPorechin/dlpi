"""DLPI — фабрика приложения.

Лёгкий сервис загрузки видео/аудио по ссылкам (yt-dlp) для Raspberry Pi.
Flask 3.x, application factory, Blueprint API, JSON-ошибки, фоновый
воркер очереди в отдельном потоке.
"""

from __future__ import annotations

import base64
import hmac
import os
from typing import Any

from flask import Flask, Response, jsonify, render_template, request
from werkzeug.exceptions import HTTPException

from .api import api_bp, get_ytdlp_version
from .config import load
from .db import Database
from .mounts import suggest_download_dir
from .worker import Worker

# Тип словаря конфигурации.
Cfg = dict[str, Any]


def _parent_exists(path: str) -> bool:
    """Проверяет, существует ли родительский каталог пути.

    Если родителя нет — диск, на котором должен лежать каталог,
    скорее всего, не примонтирован.

    Args:
        path: Путь каталога (например /mnt/usb/downloads).

    Returns:
        True, если родительский каталог существует.
    """
    parent = os.path.dirname(path.rstrip("/"))
    return bool(parent) and os.path.isdir(parent)


def _resolve_download_dir(cfg: Cfg, db: Database) -> Cfg:
    """Определяет итоговый каталог загрузок.

    Приоритет: сохранённый через веб-интерфейс путь (таблица settings
    в БД) → путь из TOML-конфига. Если родительский каталог выбранного
    пути не существует (диск не примонтирован), пробуем найти диск
    автоматически по /etc/fstab и /proc/mounts.

    Args:
        cfg: Словарь конфигурации (изменяется на месте).
        db: Хранилище для чтения настройки download_dir.

    Returns:
        Тот же словарь cfg с выбранным download_dir и признаком
        источника пути (download_dir_source) для отображения в UI.
    """
    web_dir = db.get_setting("download_dir")
    if web_dir:
        cfg["download_dir"] = web_dir
        cfg["download_dir_source"] = "задан через веб-интерфейс"
    if not _parent_exists(cfg["download_dir"]):
        suggested = suggest_download_dir()
        if suggested:
            cfg["download_dir"] = suggested
            cfg["download_dir_source"] = "найден автоматически (диск в /mnt)"
    return cfg


def _prepare_download_dir(download_dir: str) -> None:
    """Проверяет и создаёт каталог загрузок с подпапками video/ и audio/.

    Падает с понятной ошибкой, если диск не примонтирован (иначе сервис
    молчал бы и писал на SD-карту).

    Args:
        download_dir: Корневой каталог загрузок.

    Raises:
        RuntimeError: если родительский каталог не существует.
        OSError: если каталог нельзя создать.
    """
    if not os.path.isdir(download_dir):
        if not _parent_exists(download_dir):
            parent = os.path.dirname(download_dir.rstrip("/"))
            raise RuntimeError(
                f"Каталог загрузок недоступен: {download_dir}. "
                f"Родительский каталог {parent} не существует — "
                "диск, скорее всего, не примонтирован."
            )
        os.makedirs(download_dir, exist_ok=True)
    os.makedirs(os.path.join(download_dir, "video"), exist_ok=True)
    os.makedirs(os.path.join(download_dir, "audio"), exist_ok=True)


def _authorized(cfg: Cfg) -> bool:
    """Проверяет HTTP Basic-авторизацию текущего запроса.

    Args:
        cfg: Конфигурация с ключами username/password.

    Returns:
        True, если авторизация не настроена (username пуст) или
        переданы верные учётные данные. Сравнение — за постоянное
        время (hmac.compare_digest).
    """
    username = cfg.get("username") or ""
    if not username:
        return True
    header = request.headers.get("Authorization", "")
    if not header.startswith("Basic "):
        return False
    try:
        decoded = base64.b64decode(header[6:]).decode("utf-8")
        user, _, password = decoded.partition(":")
    except Exception:
        return False
    return hmac.compare_digest(user, username) and hmac.compare_digest(
        password, cfg.get("password") or ""
    )


def _is_api_request() -> bool:
    """Проверяет, относится ли текущий запрос к API.

    Returns:
        True, если путь начинается с /api/ (для JSON-ошибок).
    """
    return request.path.startswith("/api/")


def create_app(config_path: str | None = None) -> Flask:
    """Создаёт и настраивает приложение Flask.

    Порядок инициализации: конфиг → БД → каталог загрузок (с учётом
    веб-настройки и автопоиска диска) → возврат прерванных задач в
    очередь → запуск воркера → регистрация Blueprint и hooks.

    Args:
        config_path: Путь к TOML-конфигу. Если None — ищется
            автоматически ($DLPI_CONFIG → /etc/dlpi.toml → ./dlpi.toml).

    Returns:
        Готовое приложение (используется gunicorn в wsgi.py и тестами).

    Raises:
        RuntimeError: если каталог загрузок недоступен (диск не примонтирован).
    """
    cfg = load(config_path)

    db = Database(cfg["db_path"])
    db.init()

    cfg = _resolve_download_dir(cfg, db)
    _prepare_download_dir(cfg["download_dir"])

    db.requeue_running_on_startup()

    worker = Worker(db, cfg)
    worker.start()

    app = Flask(__name__)
    app.config.update(
        DLPI_CFG=cfg,
        DLPI_DB=db,
        DLPI_WORKER=worker,
        DLPI_UPDATE={"running": False, "last_result": "", "last_time": ""},
        DLPI_VERSION=None,
    )

    app.register_blueprint(api_bp)

    app.config["DLPI_VERSION"] = get_ytdlp_version(cfg)

    # ------------------------------------------------------------ hooks

    @app.before_request
    def _auth() -> Response | None:
        """Блокирует запрос без верных учётных данных (401 + Basic-заголовок)."""
        if not _authorized(cfg):
            return Response(
                "Требуется авторизация",
                401,
                {"WWW-Authenticate": 'Basic realm="DLPI"'},
            )
        return None

    @app.errorhandler(HTTPException)
    def _http_error(exc: HTTPException) -> Response | HTTPException:
        """Отдаёт ошибки API в JSON, страницы — как есть (HTML)."""
        if _is_api_request():
            return jsonify({"error": exc.description or exc.name}), exc.code
        return exc

    @app.get("/")
    def index() -> str:
        """Главная страница с веб-интерфейсом."""
        return render_template("index.html")

    return app
