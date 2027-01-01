"""DLPI — фабрика приложения.

Лёгкий сервис загрузки видео/аудио по ссылкам (yt-dlp) для Raspberry Pi.
Flask 3.x, application factory, Blueprint API, JSON-ошибки, фоновый
воркер очереди в отдельном потоке.
"""

import base64
import hmac
import os

from flask import Flask, Response, jsonify, render_template, request
from werkzeug.exceptions import HTTPException

from .api import api_bp
from .config import load
from .db import Database
from .worker import Worker


def _prepare_download_dir(download_dir):
    """Проверяет/создаёт каталог загрузок с понятной ошибкой, если диск
    не примонтирован (иначе сервис молчал бы и писал на SD-карту)."""
    if not os.path.isdir(download_dir):
        parent = os.path.dirname(download_dir.rstrip("/"))
        if parent and not os.path.isdir(parent):
            raise RuntimeError(
                f"Каталог загрузок недоступен: {download_dir}. "
                f"Родительский каталог {parent} не существует — "
                "диск, скорее всего, не примонтирован."
            )
        os.makedirs(download_dir, exist_ok=True)
    os.makedirs(os.path.join(download_dir, "video"), exist_ok=True)
    os.makedirs(os.path.join(download_dir, "audio"), exist_ok=True)


def _authorized(cfg):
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


def _is_api_request():
    return request.path.startswith("/api/")


def create_app(config_path=None):
    cfg = load(config_path)
    _prepare_download_dir(cfg["download_dir"])

    db = Database(cfg["db_path"])
    db.init()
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

    from .api import get_ytdlp_version

    app.config["DLPI_VERSION"] = get_ytdlp_version(cfg)

    # ------------------------------------------------------------ hooks

    @app.before_request
    def _auth():
        if not _authorized(cfg):
            return Response(
                "Требуется авторизация",
                401,
                {"WWW-Authenticate": 'Basic realm="DLPI"'},
            )
        return None

    @app.errorhandler(HTTPException)
    def _http_error(exc):
        # API всегда отвечает JSON, никогда HTML
        if _is_api_request():
            return jsonify({"error": exc.description or exc.name}), exc.code
        return exc

    @app.get("/")
    def index():
        return render_template("index.html")

    return app
