"""REST API DLPI. Все ответы об ошибках — JSON (не HTML)."""

import os
import subprocess
import threading
import time

from flask import Blueprint, abort, current_app, jsonify, request, send_file

api_bp = Blueprint("api", __name__, url_prefix="/api")

_VALID_MODES = ("video", "audio")
_VALID_QUALITIES = ("480", "720", "1080", "best")
_VALID_AUDIO_FORMATS = ("mp3", "best")


def _cfg():
    return current_app.config["DLPI_CFG"]


def _db():
    return current_app.config["DLPI_DB"]


def _worker():
    return current_app.config["DLPI_WORKER"]


def _public_job(job):
    filename = ""
    if job.get("filepath"):
        filename = os.path.basename(job["filepath"])
    job_id = str(job["id"])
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
        "live": _worker().progress.get(job_id) or _worker().progress.get(job["id"]),
    }


def _safe_remove(path):
    """Удаляет файл, только если он внутри каталога загрузок."""
    root = os.path.realpath(_cfg()["download_dir"])
    real = os.path.realpath(path)
    if real.startswith(root + os.sep) and os.path.isfile(real):
        try:
            os.remove(real)
        except OSError:
            pass


@api_bp.get("/health")
def health():
    return jsonify(
        {
            "ok": True,
            "ytdlp_version": current_app.config.get("DLPI_VERSION"),
            "counts": _db().counts(),
            "update": current_app.config["DLPI_UPDATE"],
        }
    )


@api_bp.get("/jobs")
def api_jobs():
    jobs = _db().list_jobs(limit=200)
    return jsonify({"jobs": [_public_job(j) for j in jobs]})


@api_bp.post("/jobs")
def api_add_job():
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
    if _db().has_active_url(url):
        return jsonify({"error": "Эта ссылка уже в очереди или скачивается"}), 409

    job_id = _db().create_job(
        url,
        mode,
        quality if mode == "video" else None,
        audio_format if mode == "audio" else None,
    )
    return jsonify({"id": job_id}), 201


@api_bp.get("/jobs/<int:job_id>")
def api_get_job(job_id):
    job = _db().get_job(job_id)
    if not job:
        abort(404)
    return jsonify(_public_job(job))


@api_bp.post("/jobs/<int:job_id>/cancel")
def api_cancel_job(job_id):
    job = _db().get_job(job_id)
    if not job:
        abort(404)
    if not _worker().request_cancel(job_id):
        return jsonify({"error": f"Нельзя отменить задачу в статусе {job['status']}"}), 409
    return jsonify({"ok": True})


@api_bp.post("/jobs/<int:job_id>/retry")
def api_retry_job(job_id):
    job = _db().get_job(job_id)
    if not job:
        abort(404)
    _db().requeue(job_id)
    if (_db().get_job(job_id) or {}).get("status") != "queued":
        return jsonify({"error": "Повторить можно только ошибочные или отменённые задачи"}), 409
    return jsonify({"ok": True})


@api_bp.delete("/jobs/<int:job_id>")
def api_delete_job(job_id):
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
def api_download_file(job_id):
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


@api_bp.post("/ytdlp/update")
def api_update_ytdlp():
    update_state = current_app.config["DLPI_UPDATE"]
    if update_state["running"]:
        return jsonify({"error": "Обновление уже идёт"}), 409
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    script = os.path.join(root, "update-ytdlp.sh")
    if not os.path.isfile(script):
        return jsonify({"error": "Скрипт обновления не найден"}), 500

    def _run():
        update_state["running"] = True
        try:
            out = subprocess.run(
                ["bash", script],
                capture_output=True,
                text=True,
                timeout=3600,
            )
            update_state["last_result"] = (out.stdout + out.stderr).strip()[-2000:]
            current_app.config["DLPI_VERSION"] = get_ytdlp_version(_cfg())
        except Exception as exc:
            update_state["last_result"] = f"Ошибка: {exc}"
        finally:
            update_state["running"] = False
            update_state["last_time"] = time.strftime("%Y-%m-%d %H:%M:%S")

    threading.Thread(target=_run, daemon=True).start()
    return jsonify({"ok": True, "message": "Обновление запущено"})


def get_ytdlp_version(cfg):
    """Версия yt-dlp. Вызывается и из фабрики приложения (до появления
    контекста), и из обработчика обновления — поэтому конфиг передаётся
    аргументом, без current_app."""
    bin_path = cfg.get("yt_dlp_path")
    if not bin_path:
        import sys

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
