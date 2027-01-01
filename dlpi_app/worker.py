"""Воркер очереди: по одной задаче за раз, yt-dlp через subprocess.

yt-dlp вызывается с --newline, кастомным --progress-template и --print,
чтобы получать прогресс, название, id видео и итоговый путь файла.
Весь вывод (stdout+stderr) сливается в один поток и парсится по префиксам:
  DLID|<id>        — id видео (before_dl)
  DLTITLE|<название> — название (before_dl)
  DLPROG|bytes|total|speed|eta — прогресс
  DLFILE|<путь>    — итоговый файл (after_move)
"""

from __future__ import annotations

import atexit
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from typing import Any

# Тип записи задачи из БД.
Job = dict[str, Any]

# Состояние выполнения одной задачи, собираемое по выводу yt-dlp.
JobState = dict[str, Any]


class Worker:
    """Фоновый поток, который поочерёдно выполняет задачи очереди."""

    # Маркеры этапов yt-dlp → человекочитаемое описание для UI.
    _STAGE_MARKERS: tuple[tuple[str, str], ...] = (
        ("[Merger]", "склейка видео и звука…"),
        ("[ExtractAudio]", "обработка аудио…"),
        ("[Metadata]", "запись метаданных…"),
        ("[EmbedThumbnail]", "вставка обложки…"),
        ("[Xattr Metadata]", "обработка…"),
        ("[VideoRemuxer]", "переупаковка…"),
        ("[FFmpegMetadata]", "запись метаданных…"),
    )

    def __init__(self, db: Any, cfg: dict[str, Any]) -> None:
        """Создаёт воркер (поток ещё не запущен).

        Args:
            db: Экземпляр Database для чтения очереди и записи статусов.
            cfg: Словарь конфигурации (тот же объект, что в app.config,
                поэтому изменения download_dir через веб применяются
                сразу — воркер читает его при старте каждой задачи).
        """
        self.db = db
        self.cfg = cfg
        # in-memory прогресс для UI: job_id -> {percent, speed, eta, stage}
        self.progress: dict[int, dict[str, Any]] = {}
        self._current: tuple[int, subprocess.Popen] | None = None
        self._cancel_requested = threading.Event()
        self._started = False
        self._lock = threading.Lock()

    # ------------------------------------------------------------ запуск

    def start(self) -> None:
        """Запускает поток воркера и поток очистки по срокам хранения.

        Повторные вызовы игнорируются. Очистка вынесена в отдельный
        поток: основной цикл воркера занят во время загрузки, а файл
        должен удаляться точно по истечении срока.
        """
        with self._lock:
            if self._started:
                return
            self._started = True
        t = threading.Thread(target=self._loop, name="dlpi-worker", daemon=True)
        t.start()
        t2 = threading.Thread(target=self._expiry_loop, name="dlpi-expiry", daemon=True)
        t2.start()
        atexit.register(self._shutdown)

    def _shutdown(self) -> None:
        """При остановке сервиса убивает текущий процесс yt-dlp."""
        self._cancel_requested.set()
        if self._current:
            self._kill_proc(self._current[1])

    def _kill_proc(self, proc: subprocess.Popen) -> None:
        """Останавливает процесс yt-dlp: сначала мягко, затем жёстко.

        Args:
            proc: Запущенный процесс yt-dlp (создан с start_new_session,
                поэтому убивается вся группа процессов).
        """
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                proc.terminate()
            except Exception:
                pass
        try:
            proc.wait(timeout=8)
        except Exception:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def _loop(self) -> None:
        """Основной цикл: берёт задачи из очереди по одной, без пауз.

        Исключения внутри выполнения задачи не роняют воркер: задача
        помечается ошибкой, цикл продолжается.
        """
        while True:
            job = self.db.next_queued_job()
            if job is None:
                time.sleep(1.5)
                continue
            try:
                self._execute(job)
            except Exception as exc:  # не роняем воркер
                self.db.mark_error(job["id"], f"Внутренняя ошибка: {exc}")
                self.progress.pop(job["id"], None)

    # ------------------------------------------------------------ сроки хранения

    def _expiry_loop(self) -> None:
        """Цикл очистки: раз в минуту удаляет файлы с истёкшим сроком.

        Ошибки глотаются, чтобы поток жил всё время работы сервиса.
        """
        while True:
            time.sleep(60)
            try:
                self.sweep_expired()
            except Exception:
                pass

    def sweep_expired(self) -> int:
        """Удаляет файлы завершённых задач с истёкшим сроком хранения.

        Для каждой такой задачи файл удаляется (только если он лежит
        внутри каталога загрузок), а задача переводится в статус
        expired — запись остаётся в истории.

        Returns:
            Количество обработанных задач.
        """
        removed = 0
        for job in self.db.list_expired_jobs():
            self._remove_file(job.get("filepath"))
            self.db.mark_expired(job["id"])
            removed += 1
        return removed

    def _remove_file(self, path: str | None) -> None:
        """Безопасно удаляет один файл внутри каталога загрузок.

        Путь разрешается через realpath и должен лежать в download_dir;
        всё остальное (чужие каталоги, отсутствующие файлы) игнорируется.

        Args:
            path: Путь к файлу из записи задачи (может быть None).
        """
        if not path:
            return
        root = os.path.realpath(self.cfg["download_dir"])
        real = os.path.realpath(path)
        if real.startswith(root + os.sep) and os.path.isfile(real):
            try:
                os.remove(real)
            except OSError:
                pass

    # ------------------------------------------------------------ команда

    def _yt_dlp_bin(self) -> str:
        """Определяет путь к бинарнику yt-dlp.

        Returns:
            Путь из конфига (yt_dlp_path), иначе yt-dlp из venv рядом
            с текущим интерпретатором, иначе первый yt-dlp из PATH.
        """
        path = self.cfg.get("yt_dlp_path")
        if path:
            return path

        local = os.path.join(os.path.dirname(sys.executable), "yt-dlp")
        if os.path.exists(local):
            return local
        return shutil.which("yt-dlp") or "yt-dlp"

    def _build_command(self, job: Job, dest_root: str) -> list[str]:
        """Собирает аргументы командной строки yt-dlp для задачи.

        Args:
            job: Запись задачи (mode, quality/audio_format, url).
            dest_root: Каталог назначения (video/ или audio/). Шаблон
                имени файла фиксирован: <название> [<id>].<расширение>.

        Returns:
            Список аргументов для subprocess.Popen (без shell).
        """
        cfg = self.cfg
        url = job["url"]
        cmd = [
            self._yt_dlp_bin(),
            "--no-playlist",
            "--newline",
            "--retries",
            "5",
            "--progress-template",
            "DLPROG|%(progress.downloaded_bytes)s|%(progress.total_bytes)s|"
            "%(progress.speed)s|%(progress.eta)s",
            "--print",
            "before_dl:DLID|%(id)s",
            "--print",
            "before_dl:DLTITLE|%(title)s",
            "--print",
            "after_move:DLFILE|%(filepath)s",
        ]
        if cfg.get("embed_metadata"):
            cmd.append("--embed-metadata")
        cookies = cfg.get("cookies_file")
        if cookies:
            cmd += ["--cookies", cookies]

        if job["mode"] == "video":
            quality = str(job.get("quality") or "720")
            if quality == "best":
                cmd += ["-f", "bv*+ba/b", "--merge-output-format", "mp4"]
            else:
                q = int(quality)
                cmd += [
                    "-f",
                    f"bv*[height<={q}]+ba/b[height<={q}]",
                    "-S",
                    "vcodec:h264,acodec:aac",
                    "--merge-output-format",
                    "mp4",
                ]
        else:
            if job.get("audio_format") == "best":
                # оригинальный аудиопоток без перекодирования
                cmd += ["-f", "ba/b"]
            else:
                cmd += ["-x", "--audio-format", "mp3", "--audio-quality", "128K"]

        cmd += ["-o", os.path.join(dest_root, "%(title).150B [%(id)s].%(ext)s"), url]
        return cmd

    # ------------------------------------------------------------ парсинг

    @staticmethod
    def _parse_progress(value: Any) -> float | None:
        """Преобразует поле прогресса из вывода yt-dlp в число.

        Args:
            value: Строка из DLPROG-строки; может быть None, "", "None"
                или "NA", если yt-dlp ещё не знает значение.

        Returns:
            Число (байты/секунды) или None, если значение не число.
        """
        if value in (None, "", "None", "NA"):
            return None
        try:
            return float(value)
        except ValueError:
            return None

    def _read_output(self, job_id: int, proc: subprocess.Popen, state: JobState) -> None:
        """Читает объединённый stdout+stderr процесса, обновляет состояние.

        Парсит служебные строки (DLID|, DLTITLE|, DLPROG|, DLFILE|,
        ERROR:), определяет этапы по маркерам ffmpeg и не чаще раза
        в 5 секунд сохраняет прогресс в БД.

        Args:
            job_id: Идентификатор задачи (ключ в self.progress и БД).
            proc: Процесс yt-dlp с подключённым stdout.
            state: Словарь состояния задачи; дополняется ключами
                title, video_id, filepath, error.
        """
        last_db_flush = 0.0
        for line in proc.stdout:
            line = line.rstrip("\n")
            if not line:
                continue

            if line.startswith("DLPROG|"):
                parts = line.split("|")[1:]
                downloaded = self._parse_progress(parts[0] if parts else None)
                total = self._parse_progress(parts[1] if len(parts) > 1 else None)
                speed = self._parse_progress(parts[2] if len(parts) > 2 else None)
                eta = self._parse_progress(parts[3] if len(parts) > 3 else None)
                percent = None
                if downloaded is not None and total:
                    percent = min(99.9, downloaded / total * 100)
                prog = self.progress.get(job_id, {})
                prog.update(
                    percent=percent,
                    speed=speed,
                    eta=eta,
                    stage=prog.get("stage") or "скачивание…",
                )
                self.progress[job_id] = prog

                now = time.time()
                if now - last_db_flush > 5:
                    last_db_flush = now
                    try:
                        self.db.update_progress(job_id, percent or 0, prog.get("stage", ""))
                    except Exception:
                        pass

            elif line.startswith("DLID|"):
                state["video_id"] = line.split("|", 1)[1].strip() or None
                self.db.set_video_meta(job_id, state.get("title"), state["video_id"])

            elif line.startswith("DLTITLE|"):
                state["title"] = line.split("|", 1)[1].strip() or None
                self.db.set_video_meta(job_id, state["title"], state.get("video_id"))

            elif line.startswith("DLFILE|"):
                state["filepath"] = line.split("|", 1)[1].strip() or None

            elif line.startswith("ERROR:"):
                state["error"] = line[len("ERROR:") :].strip()

            else:
                for marker, stage in self._STAGE_MARKERS:
                    if marker in line:
                        prog = self.progress.get(job_id, {})
                        prog["stage"] = stage
                        self.progress[job_id] = prog
                        break

    # ------------------------------------------------------------ выполнение

    def _dest_root(self, job: Job) -> str:
        """Каталог назначения для задачи: <download_dir>/video или /audio.

        Args:
            job: Запись задачи (используется только поле mode).

        Returns:
            Абсолютный путь к подкаталогу загрузок.
        """
        sub = "video" if job["mode"] == "video" else "audio"
        return os.path.join(self.cfg["download_dir"], sub)

    def _cleanup_partials(self, job: Job, dest_root: str) -> None:
        """Удаляет недокачанные файлы текущего/предыдущего запуска задачи.

        Ищутся файлы с меткой ``[<video_id>]`` в имени. Файлы старше
        started_at более чем на 5 минут не трогаются (это остатки
        другого, давнего запуска).

        Args:
            job: Запись задачи (нужны video_id и started_at).
            dest_root: Каталог, в котором искать остатки.
        """
        video_id = job.get("video_id")
        if not video_id or not os.path.isdir(dest_root):
            return
        tag = f"[{video_id}]"
        started = job.get("started_at")
        cutoff = 0.0
        if started:
            try:
                cutoff = time.mktime(time.strptime(started, "%Y-%m-%d %H:%M:%S")) - 300
            except ValueError:
                cutoff = 0.0
        for name in os.listdir(dest_root):
            if tag not in name:
                continue
            path = os.path.join(dest_root, name)
            try:
                if cutoff and os.path.getmtime(path) < cutoff:
                    continue  # файл от другого (старого) запуска — не трогаем
                if os.path.isdir(path):
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    os.remove(path)
            except OSError:
                pass

    def _find_result_file(self, dest_root: str, video_id: str | None) -> str | None:
        """Запасной поиск итогового файла по id, если не получили DLFILE.

        Args:
            dest_root: Каталог, в котором искать.
            video_id: Идентификатор видео (метка в имени файла).

        Returns:
            Путь к самому свежему подходящему файлу с этой меткой или None.
        """
        if not video_id or not os.path.isdir(dest_root):
            return None
        tag = f"[{video_id}]"
        candidates = [
            os.path.join(dest_root, name)
            for name in os.listdir(dest_root)
            if tag in name and os.path.isfile(os.path.join(dest_root, name))
        ]
        if not candidates:
            return None
        return max(candidates, key=os.path.getmtime)

    def _execute(self, job: Job) -> None:
        """Выполняет одну задачу целиком: от запуска yt-dlp до итога.

        Args:
            job: Запись задачи в статусе queued.

        Итог отражается в БД: done (файл найден), error (процесс упал
        или файл не найден) либо cancelled (был запрошен отмена).
        """
        job_id = job["id"]
        dest_root = self._dest_root(job)
        os.makedirs(dest_root, exist_ok=True)

        self.db.mark_running(job_id)
        job = self.db.get_job(job_id) or job
        self.progress[job_id] = {
            "percent": None,
            "speed": None,
            "eta": None,
            "stage": "получение информации…",
        }
        self._cancel_requested.clear()

        # при повторе убираем остатки прошлой попытки
        self._cleanup_partials(job, dest_root)

        cmd = self._build_command(job, dest_root)
        state: JobState = {
            "title": job.get("title"),
            "video_id": job.get("video_id"),
            "filepath": None,
            "error": None,
        }

        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                start_new_session=True,
            )
        except Exception as exc:
            self.db.mark_error(job_id, f"Не удалось запустить yt-dlp: {exc}")
            self.progress.pop(job_id, None)
            return

        self._current = (job_id, proc)
        try:
            self._read_output(job_id, proc, state)
            rc = proc.wait()
        finally:
            self._current = None

        if self._cancel_requested.is_set():
            self._cleanup_partials(self.db.get_job(job_id) or job, dest_root)
            self.db.mark_cancelled(job_id)
            self.progress.pop(job_id, None)
            return

        if rc == 0:
            filepath = state.get("filepath")
            if not filepath or not os.path.isfile(filepath):
                filepath = self._find_result_file(dest_root, state.get("video_id"))
            if filepath and os.path.isfile(filepath):
                title = state.get("title") or os.path.basename(filepath)
                self.db.mark_done(job_id, title, filepath, os.path.getsize(filepath))
                self.progress.pop(job_id, None)
                return

        error = state.get("error") or f"yt-dlp завершился с кодом {rc}"
        self._cleanup_partials(self.db.get_job(job_id) or job, dest_root)
        self.db.mark_error(job_id, error)
        self.progress.pop(job_id, None)

    # ------------------------------------------------------------ API

    def request_cancel(self, job_id: int) -> bool:
        """Просит воркер отменить текущую задачу (или снять queued-задачу).

        Args:
            job_id: Идентификатор задачи.

        Returns:
            True, если отмена принята (queued-задача снята сразу или
            running-задача получила сигнал отмены), False — если задача
            не найдена или её статус не позволяет отмену.
        """
        job = self.db.get_job(job_id)
        if not job:
            return False
        if job["status"] == "queued":
            self.db.mark_cancelled(job_id)
            return True
        if job["status"] == "running" and self._current and self._current[0] == job_id:
            self._cancel_requested.set()
            self._kill_proc(self._current[1])
            return True
        return False
