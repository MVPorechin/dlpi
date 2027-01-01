"""Воркер очереди: по одной задаче за раз, yt-dlp через subprocess.

yt-dlp вызывается с --newline, кастомным --progress-template и --print,
чтобы получать прогресс, название, id видео и итоговый путь файла.
Весь вывод (stdout+stderr) сливается в один поток и парсится по префиксам:
  DLID|<id>        — id видео (before_dl)
  DLTITLE|<название> — название (before_dl)
  DLPROG|bytes|total|speed|eta — прогресс
  DLFILE|<путь>    — итоговый файл (after_move)
"""

import atexit
import os
import shutil
import signal
import subprocess
import threading
import time


class Worker:
    def __init__(self, db, cfg):
        self.db = db
        self.cfg = cfg
        # in-memory прогресс для UI: job_id -> {percent, speed, eta, stage}
        self.progress = {}
        self._current = None  # (job_id, Popen)
        self._cancel_requested = threading.Event()
        self._started = False
        self._lock = threading.Lock()

    # ------------------------------------------------------------ запуск

    def start(self):
        """Запускает поток воркера (идемпотентно)."""
        with self._lock:
            if self._started:
                return
            self._started = True
        t = threading.Thread(target=self._loop, name="dlpi-worker", daemon=True)
        t.start()
        atexit.register(self._shutdown)

    def _shutdown(self):
        """При остановке сервиса убиваем текущий процесс yt-dlp."""
        self._cancel_requested.set()
        if self._current:
            self._kill_proc(self._current[1])

    def _kill_proc(self, proc):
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

    def _loop(self):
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

    # ------------------------------------------------------------ команда

    def _yt_dlp_bin(self):
        path = self.cfg.get("yt_dlp_path")
        if path:
            return path
        import sys

        local = os.path.join(os.path.dirname(sys.executable), "yt-dlp")
        if os.path.exists(local):
            return local
        return shutil.which("yt-dlp") or "yt-dlp"

    def _build_command(self, job, dest_root):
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
    def _parse_progress(value):
        if value in (None, "", "None", "NA"):
            return None
        try:
            return float(value)
        except ValueError:
            return None

    _STAGE_MARKERS = (
        ("[Merger]", "склейка видео и звука…"),
        ("[ExtractAudio]", "обработка аудио…"),
        ("[Metadata]", "запись метаданных…"),
        ("[EmbedThumbnail]", "вставка обложки…"),
        ("[Xattr Metadata]", "обработка…"),
        ("[VideoRemuxer]", "переупаковка…"),
        ("[FFmpegMetadata]", "запись метаданных…"),
    )

    def _read_output(self, job_id, proc, state):
        """Читает объединённый stdout+stderr, обновляет state/progress/БД."""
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
                    percent=percent, speed=speed, eta=eta, stage=prog.get("stage") or "скачивание…"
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

    def _dest_root(self, job):
        sub = "video" if job["mode"] == "video" else "audio"
        return os.path.join(self.cfg["download_dir"], sub)

    def _cleanup_partials(self, job, dest_root):
        """Удаляет недокачанные файлы текущего/предыдущего запуска задачи."""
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

    def _find_result_file(self, dest_root, video_id):
        """Запасной поиск итогового файла по id, если не получили DLFILE."""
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

    def _execute(self, job):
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
        state = {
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

    def request_cancel(self, job_id):
        """Просит воркер отменить текущую задачу (или снять queued-задачу)."""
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
