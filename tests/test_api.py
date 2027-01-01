"""Интеграционные тесты API с заглушкой yt-dlp (без сети).

Запуск: pytest tests/ -v
"""

import os
import time


def _wait_for(client, job_id, statuses, timeout=30):
    """Ждёт, пока задача не попадёт в один из статусов."""
    deadline = time.time() + timeout
    data = None
    while time.time() < deadline:
        data = client.get(f"/api/jobs/{job_id}").get_json()
        if data["status"] in statuses:
            return data
        time.sleep(0.3)
    raise AssertionError(f"задача {job_id} не дошла до {statuses}, статус: {data}")


def test_index_renders(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "DLPI" in r.get_data(as_text=True)


def test_health(client):
    data = client.get("/api/health").get_json()
    assert data["ok"] is True


def test_bad_url_rejected(client):
    r = client.post("/api/jobs", json={"url": "ftp://example.com", "mode": "video"})
    assert r.status_code == 400
    assert "error" in r.get_json()


def test_bad_mode_rejected(client):
    r = client.post("/api/jobs", json={"url": "https://x.ru", "mode": "torrent"})
    assert r.status_code == 400


def test_duplicate_active_url_rejected(client):
    url = "https://youtube.com/watch?v=dup1"
    r1 = client.post("/api/jobs", json={"url": url, "mode": "video"})
    assert r1.status_code == 201
    r2 = client.post("/api/jobs", json={"url": url, "mode": "video"})
    assert r2.status_code == 409


def test_api_404_is_json(client):
    r = client.get("/api/jobs/999999")
    assert r.status_code == 404
    assert r.is_json
    assert "error" in r.get_json()


def test_full_video_flow(client):
    """Добавление -> скачивание -> файл на диске -> выдача -> удаление."""
    video_dir = os.path.join(client.application.config["DLPI_CFG"]["download_dir"], "video")
    r = client.post(
        "/api/jobs",
        json={
            "url": "https://youtube.com/watch?v=flow1",
            "mode": "video",
            "quality": "720",
        },
    )
    assert r.status_code == 201
    job_id = r.get_json()["id"]

    data = _wait_for(client, job_id, {"done", "error"})
    assert data["status"] == "done", data["error"]
    assert data["title"]
    assert data["filename"]

    path = os.path.join(video_dir, data["filename"])
    assert os.path.isfile(path)

    dl = client.get(f"/api/files/{job_id}/download")
    assert dl.status_code == 200
    assert dl.data.startswith(b"stub-video-content")

    r = client.delete(f"/api/jobs/{job_id}")
    assert r.status_code == 200
    assert not os.path.exists(path)
    assert client.get(f"/api/jobs/{job_id}").status_code == 404


def test_audio_flow(client):
    audio_dir = os.path.join(client.application.config["DLPI_CFG"]["download_dir"], "audio")
    r = client.post(
        "/api/jobs",
        json={
            "url": "https://youtube.com/watch?v=audio1",
            "mode": "audio",
            "audio_format": "mp3",
        },
    )
    job_id = r.get_json()["id"]
    data = _wait_for(client, job_id, {"done", "error"})
    assert data["status"] == "done", data["error"]
    assert os.path.isfile(os.path.join(audio_dir, data["filename"]))


def test_cancel_running_job(client):
    video_dir = os.path.join(client.application.config["DLPI_CFG"]["download_dir"], "video")
    os.makedirs(video_dir, exist_ok=True)
    before = set(os.listdir(video_dir))

    os.environ["STUB_SLEEP"] = "8"
    try:
        r = client.post(
            "/api/jobs",
            json={
                "url": "https://youtube.com/watch?v=cancel1",
                "mode": "video",
            },
        )
        job_id = r.get_json()["id"]
        _wait_for(client, job_id, {"running"}, timeout=20)

        r = client.post(f"/api/jobs/{job_id}/cancel")
        assert r.status_code == 200

        data = _wait_for(client, job_id, {"cancelled"}, timeout=20)
        assert data["status"] == "cancelled"
        # временные файлы отменённой задачи убраны, ничего нового не осталось
        after = set(os.listdir(video_dir))
        assert after - before == set()
    finally:
        os.environ.pop("STUB_SLEEP", None)


def test_error_then_retry(client):
    """Ошибка -> повтор (снова ошибка) -> повтор после починки -> успех."""
    os.environ["STUB_FAIL"] = "1"
    try:
        r = client.post(
            "/api/jobs",
            json={
                "url": "https://youtube.com/watch?v=fail1",
                "mode": "audio",
                "audio_format": "mp3",
            },
        )
        job_id = r.get_json()["id"]

        data = _wait_for(client, job_id, {"error"})
        assert "искусственная" in data["error"]

        # повтор при всё ещё падающей заглушке — снова ошибка
        r = client.post(f"/api/jobs/{job_id}/retry")
        assert r.status_code == 200
        data = _wait_for(client, job_id, {"error"})
    finally:
        os.environ.pop("STUB_FAIL", None)

    r = client.post(f"/api/jobs/{job_id}/retry")
    assert r.status_code == 200
    data = _wait_for(client, job_id, {"done"})
    assert data["status"] == "done"


def test_cannot_retry_or_delete_active(client):
    r = client.post(
        "/api/jobs",
        json={
            "url": "https://youtube.com/watch?v=active1",
            "mode": "video",
        },
    )
    job_id = r.get_json()["id"]
    # queued/running нельзя удалить
    r = client.delete(f"/api/jobs/{job_id}")
    assert r.status_code == 409
    # отменяем, чтобы не мешать другим тестам
    client.post(f"/api/jobs/{job_id}/cancel")


# ---------------------------------------------------------------- настройки


# ---------------------------------------------------------------- сроки хранения


def test_retention_validation(client):
    """Срок хранения проверяется на сервере: 1–48 часов, целое число."""
    base = {"url": "https://youtube.com/watch?v=ret0", "mode": "video"}
    for bad in (0, 49, -1, "abc", True):
        r = client.post("/api/jobs", json={**base, "retention_hours": bad})
        assert r.status_code == 400, bad
    r = client.post("/api/jobs", json={**base, "retention_hours": 2})
    assert r.status_code == 201
    job_id = r.get_json()["id"]
    data = client.get(f"/api/jobs/{job_id}").get_json()
    assert data["retention_hours"] == 2
    client.post(f"/api/jobs/{job_id}/cancel")


def test_retention_expiry_cleanup(client):
    """По истечении срока воркер удаляет файл и переводит задачу в expired;
    истёкшую задачу можно скачать заново."""
    db = client.application.config["DLPI_DB"]
    worker = client.application.config["DLPI_WORKER"]

    r = client.post(
        "/api/jobs",
        json={
            "url": "https://youtube.com/watch?v=ret-expiry1",
            "mode": "video",
            "retention_hours": 1,
        },
    )
    job_id = r.get_json()["id"]
    data = _wait_for(client, job_id, {"done", "error"})
    assert data["status"] == "done", data["error"]
    assert data["expires_at"]  # срок хранения назначен

    # имитируем истечение срока (в реальности его назначает mark_done)
    with db._lock, db._conn() as conn:
        conn.execute("UPDATE jobs SET expires_at = '2000-01-01 00:00:00' WHERE id = ?", (job_id,))

    removed = worker.sweep_expired()
    assert removed >= 1

    data = client.get(f"/api/jobs/{job_id}").get_json()
    assert data["status"] == "expired"
    video_dir = os.path.join(client.application.config["DLPI_CFG"]["download_dir"], "video")
    assert not os.path.exists(os.path.join(video_dir, data["filename"]))

    # истёкшую задачу можно повторить
    r = client.post(f"/api/jobs/{job_id}/retry")
    assert r.status_code == 200
    client.post(f"/api/jobs/{job_id}/cancel")


def test_settings_get(client):
    data = client.get("/api/settings").get_json()
    assert data["download_dir"]
    assert data["download_dir_source"]
    assert isinstance(data["disks"], list)
    assert data["auth_enabled"] is False


def test_settings_invalid_path_rejected(client):
    r = client.post("/api/settings", json={"download_dir": "relative/path"})
    assert r.status_code == 400
    assert "error" in r.get_json()

    r = client.post("/api/settings", json={"download_dir": "/no-such-root-xyz/downloads"})
    assert r.status_code == 400


def test_settings_change_applies_and_persists(client, tmp_path):
    """Смена каталога через веб: применяется сразу, живёт в БД,
    новые задачи падают в новый каталог."""
    original = client.application.config["DLPI_CFG"]["download_dir"]
    new_dir = str(tmp_path / "changed-downloads")

    r = client.post("/api/settings", json={"download_dir": new_dir})
    assert r.status_code == 200
    assert client.application.config["DLPI_CFG"]["download_dir"] == new_dir

    # сохраняется в БД (переживёт перезапуск сервиса)
    db = client.application.config["DLPI_DB"]
    assert db.get_setting("download_dir") == new_dir
    # подпапки созданы
    assert os.path.isdir(os.path.join(new_dir, "video"))
    assert os.path.isdir(os.path.join(new_dir, "audio"))

    # новая задача скачивается уже в новый каталог
    r = client.post(
        "/api/jobs",
        json={"url": "https://youtube.com/watch?v=setdir1", "mode": "video"},
    )
    job_id = r.get_json()["id"]
    data = _wait_for(client, job_id, {"done", "error"})
    assert data["status"] == "done", data["error"]
    assert os.path.isfile(os.path.join(new_dir, "video", data["filename"]))

    # возвращаем обратно, чтобы не влиять на другие проверки
    client.post("/api/settings", json={"download_dir": original})
    assert client.application.config["DLPI_CFG"]["download_dir"] == original
