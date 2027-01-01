"""SQLite-хранилище очереди и история задач.

Класс Database вместо глобального состояния — чтобы тесты могли
создавать независимые экземпляры с разной базой. Все запросы сериализуются
через threading.Lock (воркер и потоки Flask работают параллельно).
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from typing import Any

# Схема базы: задачи и настройки. Применяется идемпотентно (IF NOT EXISTS).
SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    url             TEXT NOT NULL,
    mode            TEXT NOT NULL,              -- video | audio
    quality         TEXT,                       -- 480 | 720 | 1080 | best (видео)
    audio_format    TEXT,                       -- mp3 | best   (аудио)
    status          TEXT NOT NULL DEFAULT 'queued',
    title           TEXT,
    video_id        TEXT,
    filepath        TEXT,
    filesize        INTEGER,
    error           TEXT,
    progress        REAL NOT NULL DEFAULT 0,
    stage           TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,
    started_at      TEXT,
    finished_at     TEXT,
    retention_hours INTEGER,                    -- срок хранения файла, часов
    expires_at      TEXT                        -- когда файл будет удалён
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs (status);
CREATE INDEX IF NOT EXISTS idx_jobs_expires ON jobs (status, expires_at);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

# Срок хранения по умолчанию, если не задан (часов).
DEFAULT_RETENTION_HOURS = 24

# Тип записи задачи/настройки как её отдаёт БД.
Job = dict[str, Any]


def _now() -> str:
    """Текущее время в формате, совместимом со всеми запросами БД.

    Returns:
        Строка вида ``2026-01-01 12:34:56`` (локальное время).
    """
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _shift(hours: float) -> str:
    """Время сейчас, сдвинутое на ``hours`` часов вперёд.

    Args:
        hours: Величина сдвига в часах (может быть дробной).

    Returns:
        Строка времени в том же формате, что и у _now().
    """
    return (datetime.now() + timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")


class Database:
    """Очередь задач и настройки DLPI в одном SQLite-файле (режим WAL)."""

    def __init__(self, path: str) -> None:
        """Создаёт объект хранилища (файл ещё не создаётся).

        Args:
            path: Путь к файлу базы данных. Директория будет создана
                при вызове init().
        """
        self.path = path
        self._lock = threading.Lock()

    def init(self) -> None:
        """Создаёт директорию базы, применяет схему и мигрирует старые БД."""
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with self._lock, self._conn() as conn:
            conn.executescript(SCHEMA)
            self._migrate(conn)

    def _migrate(self, conn: sqlite3.Connection) -> None:
        """Добавляет в существующую таблицу jobs новые колонки.

        База на уже установленном сервисе создана старой схемой;
        CREATE TABLE IF NOT EXISTS её не обновит, поэтому колонки
        срока хранения добираются через ALTER TABLE (идемпотентно).

        Args:
            conn: Открытое соединение с базой.
        """
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(jobs)")}
        if "retention_hours" not in cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN retention_hours INTEGER")
        if "expires_at" not in cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN expires_at TEXT")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_expires ON jobs (status, expires_at)")

    def _conn(self) -> sqlite3.Connection:
        """Открывает новое соединение с базой.

        Returns:
            Соединение с включённым WAL и строками как dict-подобными
            объектами (sqlite3.Row). Вызывающий код закрывает соединение
            через ``with``.
        """
        conn = sqlite3.connect(self.path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    # ------------------------------------------------------------ создание

    def create_job(
        self,
        url: str,
        mode: str,
        quality: str | None,
        audio_format: str | None,
        retention_hours: int = DEFAULT_RETENTION_HOURS,
    ) -> int:
        """Добавляет новую задачу в очередь.

        Args:
            url: Ссылка на видео/аудио.
            mode: Режим загрузки: ``video`` или ``audio``.
            quality: Качество видео (``480``/``720``/``1080``/``best``)
                или None для аудиозадач.
            audio_format: Формат аудио (``mp3``/``best``) или None
                для видеозадач.
            retention_hours: Сколько часов хранить готовый файл
                (1–48); по истечении воркер удалит файл.

        Returns:
            id созданной задачи.
        """
        with self._lock, self._conn() as conn:
            cur = conn.execute(
                "INSERT INTO jobs (url, mode, quality, audio_format, status,"
                " created_at, retention_hours)"
                " VALUES (?, ?, ?, ?, 'queued', ?, ?)",
                (url, mode, quality, audio_format, _now(), retention_hours),
            )
            return int(cur.lastrowid)

    # ------------------------------------------------------------ чтение

    def next_queued_job(self) -> Job | None:
        """Возвращает первую задачу в очереди (самую старую).

        Returns:
            Запись задачи или None, если очередь пуста.
        """
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM jobs WHERE status = 'queued' ORDER BY id LIMIT 1"
            ).fetchone()
            return dict(row) if row else None

    def get_job(self, job_id: int) -> Job | None:
        """Возвращает задачу по id.

        Args:
            job_id: Идентификатор задачи.

        Returns:
            Запись задачи или None, если задача не найдена.
        """
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            return dict(row) if row else None

    def list_jobs(self, limit: int = 200) -> list[Job]:
        """Возвращает список задач от новых к старым.

        Args:
            limit: Максимум задач в ответе.

        Returns:
            Список записей задач (не более limit, по убыванию id).
        """
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            return [dict(r) for r in rows]

    def has_active_url(self, url: str) -> bool:
        """Проверяет, есть ли уже активная задача с такой ссылкой.

        Args:
            url: Ссылка для проверки.

        Returns:
            True, если ссылка уже в очереди или скачивается
            (статус queued/running).
        """
        with self._conn() as conn:
            row = conn.execute(
                "SELECT 1 FROM jobs WHERE url=? AND status IN ('queued','running') LIMIT 1",
                (url,),
            ).fetchone()
            return row is not None

    def counts(self) -> dict[str, int]:
        """Считает задачи по статусам.

        Returns:
            Словарь «статус → количество», например ``{"done": 5}``.
        """
        with self._conn() as conn:
            rows = conn.execute("SELECT status, COUNT(*) AS n FROM jobs GROUP BY status").fetchall()
            return {r["status"]: r["n"] for r in rows}

    # ------------------------------------------------------------ статусы

    def mark_running(self, job_id: int) -> None:
        """Переводит задачу в статус running и сбрасывает старый прогресс.

        Args:
            job_id: Идентификатор задачи.
        """
        with self._lock, self._conn() as conn:
            conn.execute(
                "UPDATE jobs SET status='running', started_at=?, progress=0, stage='', "
                "error=NULL, filepath=NULL, filesize=NULL, expires_at=NULL WHERE id=?",
                (_now(), job_id),
            )

    def update_progress(self, job_id: int, progress: float, stage: str) -> None:
        """Сохраняет текущий прогресс загрузки задачи.

        Args:
            job_id: Идентификатор задачи.
            progress: Прогресс в процентах (0–100).
            stage: Текстовое описание текущего этапа.
        """
        with self._lock, self._conn() as conn:
            conn.execute(
                "UPDATE jobs SET progress=?, stage=? WHERE id=?",
                (progress, stage, job_id),
            )

    def set_video_meta(self, job_id: int, title: str | None, video_id: str | None) -> None:
        """Сохраняет название и id видео, полученные от yt-dlp.

        Args:
            job_id: Идентификатор задачи.
            title: Название видео (может быть None).
            video_id: Идентификатор видео на сайте (может быть None).
        """
        with self._lock, self._conn() as conn:
            conn.execute(
                "UPDATE jobs SET title=?, video_id=? WHERE id=?",
                (title, video_id, job_id),
            )

    def mark_done(self, job_id: int, title: str, filepath: str, filesize: int) -> None:
        """Помечает задачу успешно завершённой и назначает срок хранения.

        Срок хранения (retention_hours) отсчитывается от момента
        завершения: в expires_at записывается момент, когда файл
        будет удалён воркером.

        Args:
            job_id: Идентификатор задачи.
            title: Итоговое название.
            filepath: Абсолютный путь к готовому файлу.
            filesize: Размер файла в байтах.
        """
        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT retention_hours FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
            hours = (row["retention_hours"] if row else None) or DEFAULT_RETENTION_HOURS
            conn.execute(
                "UPDATE jobs SET status='done', title=?, filepath=?, filesize=?, "
                "progress=100, stage='готово', error=NULL, finished_at=?, expires_at=? "
                "WHERE id=?",
                (title, filepath, filesize, _now(), _shift(hours), job_id),
            )

    def mark_expired(self, job_id: int) -> None:
        """Помечает задачу как expired: файл по сроку хранения удалён.

        Args:
            job_id: Идентификатор задачи.
        """
        with self._lock, self._conn() as conn:
            conn.execute(
                "UPDATE jobs SET status='expired', error=NULL, stage='файл удалён"
                " (истёк срок хранения)' WHERE id=?",
                (job_id,),
            )

    def list_expired_jobs(self) -> list[Job]:
        """Возвращает завершённые задачи, у которых истёк срок хранения.

        Returns:
            Список задач со статусом done и expires_at в прошлом
            (старые задачи без expires_at не затрагиваются).
        """
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE status='done' AND expires_at IS NOT NULL"
                " AND expires_at <= ? ORDER BY id",
                (_now(),),
            ).fetchall()
            return [dict(r) for r in rows]

    def mark_error(self, job_id: int, error: str) -> None:
        """Помечает задачу ошибкой.

        Args:
            job_id: Идентификатор задачи.
            error: Текст ошибки (обрезается до 2000 символов).
        """
        with self._lock, self._conn() as conn:
            conn.execute(
                "UPDATE jobs SET status='error', error=?, finished_at=? WHERE id=?",
                (error[:2000], _now(), job_id),
            )

    def mark_cancelled(self, job_id: int) -> None:
        """Помечает задачу отменённой.

        Args:
            job_id: Идентификатор задачи.
        """
        with self._lock, self._conn() as conn:
            conn.execute(
                "UPDATE jobs SET status='cancelled', error=NULL, finished_at=? WHERE id=?",
                (_now(), job_id),
            )

    def requeue(self, job_id: int) -> None:
        """Возвращает задачу в очередь для повтора.

        Повтор возможен для задач в статусах error/cancelled/expired
        (истёкшую задачу можно скачать заново); остальные статусы
        игнорируются (см. SQL WHERE).

        Args:
            job_id: Идентификатор задачи.
        """
        with self._lock, self._conn() as conn:
            conn.execute(
                "UPDATE jobs SET status='queued', progress=0, stage='', error=NULL, "
                "started_at=NULL, finished_at=NULL, expires_at=NULL WHERE id=? "
                "AND status IN ('error', 'cancelled', 'expired')",
                (job_id,),
            )

    def delete_job(self, job_id: int) -> None:
        """Удаляет запись задачи из базы (файл удаляется вызывающим кодом).

        Args:
            job_id: Идентификатор задачи.
        """
        with self._lock, self._conn() as conn:
            conn.execute("DELETE FROM jobs WHERE id=?", (job_id,))

    def requeue_running_on_startup(self) -> None:
        """Возвращает в очередь задачи, прерванные перезапуском сервиса.

        Вызывается один раз при старте приложения: всё, что было в
        статусе running, снова ставится в queued.
        """
        with self._lock, self._conn() as conn:
            conn.execute("UPDATE jobs SET status='queued', started_at=NULL WHERE status='running'")

    # ------------------------------------------------------------ настройки

    def get_setting(self, key: str, default: str | None = None) -> str | None:
        """Читает настройку, сохранённую через веб-интерфейс.

        Args:
            key: Ключ настройки (например ``download_dir``).
            default: Значение по умолчанию, если настройка не задана.

        Returns:
            Значение настройки или default.
        """
        with self._conn() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        """Сохраняет настройку (заменяет предыдущее значение).

        Args:
            key: Ключ настройки.
            value: Значение (приводится к строке).
        """
        with self._lock, self._conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                (key, str(value)),
            )
