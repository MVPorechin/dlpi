"""REST API DLPI. Все ответы об ошибках — JSON (не HTML).

Все обработчики живут в Blueprint ``/api``. Ошибки HTTP превращаются
в JSON глобальным обработчиком в dlpi_app/__init__.py.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from typing import Any

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    jsonify,
    request,
    send_file,
)

from .db import DEFAULT_RETENTION_HOURS, Database, Job
from .mounts import find_disk_candidates
from .worker import Worker

api_bp = Blueprint("api", __name__, url_prefix="/api")

# Допустимые значения полей задачи при создании.
_VALID_MODES = ("video", "audio")
_VALID_QUALITIES = ("480", "720", "1080", "best")
_VALID_AUDIO_FORMATS = ("mp3", "best")

# Границы срока хранения файла (часов).
MIN_RETENTION_HOURS = 1
MAX_RETENTION_HOURS = 48


def _cfg() -> dict[str, Any]:
    """Возвращает словарь конфигурации текущего приложения.

    Returns:
        Конфиг DLPI (тот же объект, что использует воркер).
    """
    return current_app.config["DLPI_CFG"]


def _db() -> Database:
    """Возвращает хранилище задач текущего приложения.

    Returns:
        Экземпляр Database из app.config.
    """
    return current_app.config["DLPI_DB"]


def _worker() -> Worker:
    """Возвращает воркер очереди текущего приложения.

    Returns:
        Экземпляр Worker из app.config.
    """
    return current_app.config["DLPI_WORKER"]


def _public_job(job: Job) -> dict[str, Any]:
    """Преобразует запись задачи в публичный JSON-представление.

    Полный путь к файлу наружу не отдаётся — только имя файла.

    Args:
        job: Запись задачи из БД.

    Returns:
        Словарь для jsonify: поля задачи + live-прогресс воркера,
        если задача сейчас выполняется.
    """
    filename = ""
    if job.get("filepath"):
        filename = os.path.basename(job["filepath"])
    return {
        "id": job["id"],
        "url": job["url"],
        "mode": job["mode"],
        "quality": job.get("quality"),
        "audio_format": job.get("audio_format"),
        "status": job["status"],
        "title": job.get("title") or "",
        "filename": filename,
        "filesize": job.get("filesize"),
        "error": job.get("error") or "",
        "progress": job.get("progress") or 0,
        "stage": job.get("stage") or "",
        "created_at": job.get("created_at"),
        "started_at": job.get("started_at"),
        "finished_at": job.get("finished_at"),
        "retention_hours": job.get("retention_hours"),
        "expires_at": job.get("expires_at"),
        "live": _worker().progress.get(job["id"]),
    }


def _safe_remove(path: str) -> None:
    """Удаляет файл, только если он находится внутри каталога загрузок.

    Защита от удаления чего-угодно: путь разрешается через realpath
    и должен лежать в download_dir. Ошибки удаления игнорируются —
    запись из БД удаляется в любом случае.

    Args:
        path: Путь к файлу из записи задачи.
    """
    root = os.path.realpath(_cfg()["download_dir"])
    real = os.path.realpath(path)
    if real.startswith(root + os.sep) and os.path.isfile(real):
        try:
            os.remove(real)
        except OSError:
            pass


# ------------------------------------------------------------ настройки


@api_bp.get("/settings")
def api_get_settings() -> Response:
    """Возвращает настройки хранения: текущий каталог загрузок,
    источник пути и список дисков-кандидатов из fstab/proc/mounts."""
    cfg = _cfg()
    return jsonify(
        {
            "download_dir": cfg["download_dir"],
            "download_dir_source": cfg.get("download_dir_source", "из конфига"),
            "disks": find_disk_candidates(),
            "auth_enabled": bool(cfg.get("username")),
        }
    )


@api_bp.post("/settings")
def api_update_settings() -> Response | tuple[Response, int]:
    """Меняет каталог загрузок.

    Ожидает JSON ``{"download_dir": "/mnt/usb/downloads"}``. Путь
    сохраняется в БД (переживает перезапуск) и применяется сразу.

    Returns:
        200 с новым путём или ошибку 400/403 с описанием причины.
    """
    data = request.get_json(silent=True) or {}
    new_dir = (data.get("download_dir") or "").strip().rstrip("/")
    if not new_dir.startswith("/"):
        return jsonify({"error": "Нужен абсолютный путь, начинающийся с /"}), 400
    parent = os.path.dirname(new_dir)
    if not os.path.isdir(parent):
        return jsonify(
            {"error": f"Каталог {parent} не существует — диск, скорее всего, не примонтирован"}
        ), 400
    try:
        os.makedirs(new_dir, exist_ok=True)
        os.makedirs(os.path.join(new_dir, "video"), exist_ok=True)
        os.makedirs(os.path.join(new_dir, "audio"), exist_ok=True)
    except OSError as exc:
        return jsonify({"error": f"Не удалось создать каталог: {exc}"}), 400
    if not os.access(new_dir, os.W_OK | os.X_OK):
        return jsonify({"error": "Нет прав на запись в этот каталог"}), 403

    # сохраняем в БД (переживает перезапуск) и применяем сразу:
    # worker читает cfg["download_dir"] при старте каждой задачи
    _db().set_setting("download_dir", new_dir)
    _cfg()["download_dir"] = new_dir
    _cfg()["download_dir_source"] = "задан через веб-интерфейс"
    return jsonify({"ok": True, "download_dir": new_dir})


# ------------------------------------------------------------ состояние


@api_bp.get("/health")
def health() -> Response:
    """Состояние сервиса: версия yt-dlp, счётчики задач, статус обновления."""
    return jsonify(
        {
            "ok": True,
            "ytdlp_version": current_app.config.get("DLPI_VERSION"),
            "counts": _db().counts(),
            "update": current_app.config["DLPI_UPDATE"],
        }
    )


# ------------------------------------------------------------ задачи


@api_bp.get("/jobs")
def api_jobs() -> Response:
    """Возвращает список задач (последние 200, от новых к старым)."""
    jobs = _db().list_jobs(limit=200)
    return jsonify({"jobs": [_public_job(j) for j in jobs]})


@api_bp.post("/jobs")
def api_add_job() -> Response | tuple[Response, int]:
    """Добавляет задачу в очередь.

    Ожидает JSON: ``url`` (обязательно, http/https), ``mode``
    (video/audio), ``quality`` (для видео), ``audio_format`` (для аудио),
    ``retention_hours`` (срок хранения файла в часах, 1–48, по умолчанию 24).

    Returns:
        201 и id задачи или ошибка 400/409.
    """
    data = request.get_json(silent=True) or {}
    url = (data.get("url") or "").strip()
    mode = data.get("mode") or "video"
    quality = str(data.get("quality") or "720")
    audio_format = data.get("audio_format") or "mp3"

    if not url.startswith(("http://", "https://")):
        return jsonify({"error": "Нужна ссылка, начинающаяся с http:// или https://"}), 400
    if mode not in _VALID_MODES:
        return jsonify({"error": "Неверный режим"}), 400
    if mode == "video" and quality not in _VALID_QUALITIES:
        return jsonify({"error": "Неверное качество"}), 400
    if mode == "audio" and audio_format not in _VALID_AUDIO_FORMATS:
        return jsonify({"error": "Неверный формат аудио"}), 400

    # срок хранения: целое число часов от 1 до 48
    retention = data.get("retention_hours", DEFAULT_RETENTION_HOURS)
    if isinstance(retention, bool):
        return jsonify({"error": "Срок хранения — целое число часов"}), 400
    if not isinstance(retention, int):
        try:
            retention = int(retention)
        except (TypeError, ValueError):
            return jsonify({"error": "Срок хранения — целое число часов"}), 400
    if not (MIN_RETENTION_HOURS <= retention <= MAX_RETENTION_HOURS):
        return jsonify(
            {"error": f"Срок хранения — от {MIN_RETENTION_HOURS} до {MAX_RETENTION_HOURS} часов"}
        ), 400

    if _db().has_active_url(url):
        return jsonify({"error": "Эта ссылка уже в очереди или скачивается"}), 409

    job_id = _db().create_job(
        url,
        mode,
        quality if mode == "video" else None,
        audio_format if mode == "audio" else None,
        retention,
    )
    return jsonify({"id": job_id}), 201


@api_bp.get("/jobs/<int:job_id>")
def api_get_job(job_id: int) -> Response:
    """Возвращает одну задачу с текущим прогрессом.

    Args:
        job_id: Идентификатор задачи из URL.

    Raises:
        HTTPException 404: если задача не найдена.
    """
    job = _db().get_job(job_id)
    if not job:
        abort(404)
    return jsonify(_public_job(job))


@api_bp.post("/jobs/<int:job_id>/cancel")
def api_cancel_job(job_id: int) -> Response | tuple[Response, int]:
    """Отменяет задачу: queued снимается сразу, running получает сигнал.

    Args:
        job_id: Идентификатор задачи из URL.

    Raises:
        HTTPException 404: если задача не найдена.
    """
    job = _db().get_job(job_id)
    if not job:
        abort(404)
    if not _worker().request_cancel(job_id):
        return jsonify({"error": f"Нельзя отменить задачу в статусе {job['status']}"}), 409
    return jsonify({"ok": True})


@api_bp.post("/jobs/<int:job_id>/retry")
def api_retry_job(job_id: int) -> Response | tuple[Response, int]:
    """Ставит задачу обратно в очередь (error/cancelled/expired).

    Args:
        job_id: Идентификатор задачи из URL.

    Raises:
        HTTPException 404: если задача не найдена.
    """
    job = _db().get_job(job_id)
    if not job:
        abort(404)
    if job["status"] not in ("error", "cancelled", "expired"):
        return jsonify(
            {"error": "Повторить можно только ошибочные, отменённые или истёкшие задачи"}
        ), 409
    _db().requeue(job_id)
    return jsonify({"ok": True})


@api_bp.delete("/jobs/<int:job_id>")
def api_delete_job(job_id: int) -> Response | tuple[Response, int]:
    """Удаляет задачу из истории и (по умолчанию) её файл.

    Query-параметр ``delete_file=0`` оставляет файл на диске.
    Активные задачи (queued/running) удалить нельзя.

    Args:
        job_id: Идентификатор задачи из URL.

    Raises:
        HTTPException 404: если задача не найдена.
    """
    job = _db().get_job(job_id)
    if not job:
        abort(404)
    if job["status"] in ("queued", "running"):
        return jsonify({"error": "Сначала отмените задачу"}), 409
    delete_file = request.args.get("delete_file", "1") != "0"
    if delete_file and job.get("filepath"):
        _safe_remove(job["filepath"])
    _db().delete_job(job_id)
    return jsonify({"ok": True})


@api_bp.get("/files/<int:job_id>/download")
def api_download_file(job_id: int) -> Response:
    """Отдаёт готовый файл задачи (с поддержкой Range-запросов).

    Args:
        job_id: Идентификатор задачи из URL.

    Raises:
        HTTPException 404: если задача не завершена, файл вне каталога
            загрузок или отсутствует на диске.
    """
    job = _db().get_job(job_id)
    if not job or job["status"] != "done" or not job.get("filepath"):
        abort(404)
    root = os.path.realpath(_cfg()["download_dir"])
    real = os.path.realpath(job["filepath"])
    if not real.startswith(root + os.sep) or not os.path.isfile(real):
        abort(404)
    return send_file(
        real,
        as_attachment=True,
        download_name=os.path.basename(real),
        conditional=True,
    )


# ------------------------------------------------------------ обновление yt-dlp


@api_bp.post("/ytdlp/update")
def api_update_ytdlp() -> Response | tuple[Response, int]:
    """Запускает обновление yt-dlp в фоне (скрипт ждёт освобождения очереди).

    Returns:
        200 сразу после запуска либо 409, если обновление уже идёт.
    """
    update_state = current_app.config["DLPI_UPDATE"]
    if update_state["running"]:
        return jsonify({"error": "Обновление уже идёт"}), 409
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    script = os.path.join(root, "update-ytdlp.sh")
    if not os.path.isfile(script):
        return jsonify({"error": "Скрипт обновления не найден"}), 500

    # поток не имеет контекста запроса — захватываем объект приложения
    # заранее, иначе current_app внутри потока упадёт
    app = current_app._get_current_object()

    def _run() -> None:
        """Выполняет скрипт обновления и обновляет статус в app.config."""
        update_state["running"] = True
        try:
            out = subprocess.run(
                ["bash", script],
                capture_output=True,
                text=True,
                timeout=3600,
            )
            update_state["last_result"] = (out.stdout + out.stderr).strip()[-2000:]
            app.config["DLPI_VERSION"] = get_ytdlp_version(app.config["DLPI_CFG"])
        except Exception as exc:
            update_state["last_result"] = f"Ошибка: {exc}"
        finally:
            update_state["running"] = False
            update_state["last_time"] = time.strftime("%Y-%m-%d %H:%M:%S")

    threading.Thread(target=_run, daemon=True).start()
    return jsonify({"ok": True, "message": "Обновление запущено"})


def get_ytdlp_version(cfg: dict[str, Any]) -> str | None:
    """Определяет установленную версию yt-dlp.

    Вызывается и из фабрики приложения (до появления контекста запроса),
    и из фонового потока обновления — поэтому конфиг передаётся
    аргументом, без current_app.

    Args:
        cfg: Конфигурация DLPI (используется yt_dlp_path).

    Returns:
        Строка версии или None, если yt-dlp недоступен/не отвечает.
    """
    bin_path = cfg.get("yt_dlp_path")
    if not bin_path:
        local = os.path.join(os.path.dirname(sys.executable), "yt-dlp")
        bin_path = local if os.path.exists(local) else "yt-dlp"
    try:
        out = subprocess.run(
            [bin_path, "--version"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        return out.stdout.strip() or out.stderr.strip() or None
    except Exception:
        return None
