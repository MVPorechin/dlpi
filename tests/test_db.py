"""Тесты слоя БД: миграция старой схемы без колонок срока хранения."""

import sqlite3

from dlpi_app.db import Database


def test_migrate_old_schema(tmp_path):
    """Старая база (создана до появления retention_hours/expires_at)
    мигрирует без ошибок и данные сохраняются.

    Регрессия: CREATE INDEX по expires_at в схеме падал раньше,
    чем выполнялся ALTER TABLE, и сервис не поднимался на Pi.
    """
    path = tmp_path / "old.db"
    # создаём базу точно по старой схеме
    with sqlite3.connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE jobs (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                url         TEXT NOT NULL,
                mode        TEXT NOT NULL,
                quality     TEXT,
                audio_format TEXT,
                status      TEXT NOT NULL DEFAULT 'queued',
                title       TEXT,
                video_id    TEXT,
                filepath    TEXT,
                filesize    INTEGER,
                error       TEXT,
                progress    REAL NOT NULL DEFAULT 0,
                stage       TEXT NOT NULL DEFAULT '',
                created_at  TEXT NOT NULL,
                started_at  TEXT,
                finished_at TEXT
            );
            CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            """
        )
        conn.execute(
            "INSERT INTO jobs (url, mode, status, created_at)"
            " VALUES (?, ?, 'done', '2026-01-01 00:00:00')",
            ("https://x.ru/old", "video"),
        )

    db = Database(str(path))
    db.init()  # не должен падать

    job = db.list_jobs()[0]
    assert job["url"] == "https://x.ru/old"
    assert "retention_hours" in job and "expires_at" in job
    # новые задачи пишут срок хранения
    job_id = db.create_job("https://x.ru/new", "video", "720", None, 5)
    assert db.get_job(job_id)["retention_hours"] == 5
