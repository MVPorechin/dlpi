"""SQLite-хранилище очереди и история задач.

Класс Database вместо глобального состояния — чтобы тесты могли
создавать независимые экземпляры с разной базой.
"""

import os
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    url          TEXT NOT NULL,
    mode         TEXT NOT NULL,              -- video | audio
    quality      TEXT,                       -- 480 | 720 | 1080 | best (видео)
    audio_format TEXT,                       -- mp3 | best   (аудио)
    status       TEXT NOT NULL DEFAULT 'queued',
    title        TEXT,
    video_id     TEXT,
    filepath     TEXT,
    filesize     INTEGER,
    error        TEXT,
    progress     REAL NOT NULL DEFAULT 0,
    stage        TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL,
    started_at   TEXT,
    finished_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs (status);
"""


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


class Database:
    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()

    def init(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with self._lock, self._conn() as conn:
            conn.executescript(SCHEMA)

    def _conn(self):
        conn = sqlite3.connect(self.path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    # ------------------------------------------------------------ создание

    def create_job(self, url, mode, quality, audio_format):
        with self._lock, self._conn() as conn:
            cur = conn.execute(
                "INSERT INTO jobs (url, mode, quality, audio_format, status, created_at)"
                " VALUES (?, ?, ?, ?, 'queued', ?)",
                (url, mode, quality, audio_format, _now()),
            )
            return cur.lastrowid

    # ------------------------------------------------------------ чтение

    def next_queued_job(self):
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM jobs WHERE status = 'queued' ORDER BY id LIMIT 1"
            ).fetchone()
            return dict(row) if row else None

    def get_job(self, job_id):
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            return dict(row) if row else None

    def list_jobs(self, limit=200):
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            return [dict(r) for r in rows]

    def has_active_url(self, url):
        with self._conn() as conn:
            row = conn.execute(
                "SELECT 1 FROM jobs WHERE url=? AND status IN ('queued','running') LIMIT 1",
                (url,),
            ).fetchone()
            return row is not None

    def counts(self):
        with self._conn() as conn:
            rows = conn.execute("SELECT status, COUNT(*) AS n FROM jobs GROUP BY status").fetchall()
            return {r["status"]: r["n"] for r in rows}

    # ------------------------------------------------------------ статусы

    def mark_running(self, job_id):
        with self._lock, self._conn() as conn:
            conn.execute(
                "UPDATE jobs SET status='running', started_at=?, progress=0, stage='', "
                "error=NULL, filepath=NULL, filesize=NULL WHERE id=?",
                (_now(), job_id),
            )

    def update_progress(self, job_id, progress, stage):
        with self._lock, self._conn() as conn:
            conn.execute(
                "UPDATE jobs SET progress=?, stage=? WHERE id=?",
                (progress, stage, job_id),
            )

    def set_video_meta(self, job_id, title, video_id):
        with self._lock, self._conn() as conn:
            conn.execute(
                "UPDATE jobs SET title=?, video_id=? WHERE id=?",
                (title, video_id, job_id),
            )

    def mark_done(self, job_id, title, filepath, filesize):
        with self._lock, self._conn() as conn:
            conn.execute(
                "UPDATE jobs SET status='done', title=?, filepath=?, filesize=?, "
                "progress=100, stage='готово', error=NULL, finished_at=? WHERE id=?",
                (title, filepath, filesize, _now(), job_id),
            )

    def mark_error(self, job_id, error):
        with self._lock, self._conn() as conn:
            conn.execute(
                "UPDATE jobs SET status='error', error=?, finished_at=? WHERE id=?",
                (error[:2000], _now(), job_id),
            )

    def mark_cancelled(self, job_id):
        with self._lock, self._conn() as conn:
            conn.execute(
                "UPDATE jobs SET status='cancelled', error=NULL, finished_at=? WHERE id=?",
                (_now(), job_id),
            )

    def requeue(self, job_id):
        with self._lock, self._conn() as conn:
            conn.execute(
                "UPDATE jobs SET status='queued', progress=0, stage='', error=NULL, "
                "started_at=NULL, finished_at=NULL WHERE id=? "
                "AND status IN ('error', 'cancelled')",
                (job_id,),
            )

    def delete_job(self, job_id):
        with self._lock, self._conn() as conn:
            conn.execute("DELETE FROM jobs WHERE id=?", (job_id,))

    def requeue_running_on_startup(self):
        """Задачи, прерванные перезапуском, возвращаются в очередь."""
        with self._lock, self._conn() as conn:
            conn.execute("UPDATE jobs SET status='queued', started_at=NULL WHERE status='running'")
