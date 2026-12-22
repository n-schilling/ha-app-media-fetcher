"""Jobs: one directory and one thread each, a registry with a lock.

A job fetches a link or converts a file a client uploads. It is created in
state queued (uploading while its file arrives) and runs in the manager's thread
pool: probing, downloading (a link only), converting, then done, failed or
cancelled. Its files
live in <root>/<id>/; the files of done jobs stay for keep seconds, the files
of failed and cancelled jobs go at once. Nothing survives a restart: start()
clears the root.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
import logging
from pathlib import Path
import re
import secrets
import shutil
import threading
import time
from typing import TypedDict

from .convert import convert
from .fetcher import Fetcher, FetchError, clean_message
from .ytdlp import DownloadCancelled, Info

LOGGER = logging.getLogger("media_fetcher.jobs")

TITLE_LENGTH = 200
NOT_PRINTED = re.compile(r"[\x00-\x1f\x7f-\x9f]")
ACTIVE = frozenset({"uploading", "queued", "probing", "downloading", "converting"})
CONTENT_TYPES = {
    "m4a": "audio/mp4",
    "mp3": "audio/mpeg",
    "opus": "audio/ogg",
    "ogg": "audio/ogg",
    "flac": "audio/flac",
    "wav": "audio/wav",
    "aac": "audio/aac",
    "mp4": "video/mp4",
    "mkv": "video/x-matroska",
    "webm": "video/webm",
    "mov": "video/quicktime",
}


def content_type(path: Path) -> str:
    """By the fixed table only: a guess could name text/html or SVG, which a
    browser would render in Home Assistant's origin."""
    return CONTENT_TYPES.get(path.suffix.lstrip(".").lower(), "application/octet-stream")


def clean_title(text: str) -> str | None:
    """A title on one line and of a sensible length, wherever it comes from."""
    # Cut twice: the first keeps the work small
    return " ".join(NOT_PRINTED.sub(" ", text[: 10 * TITLE_LENGTH]).split())[:TITLE_LENGTH] or None


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def iso(ts: float | None) -> str | None:
    return _iso(ts) if ts else None


class JobError(TypedDict):
    code: str
    message: str


class JobView(TypedDict):
    """A job as the API shows it (openapi.yaml, Job)."""

    id: str
    state: str
    source: str
    url: str | None
    kind: str
    format: str
    title: str | None
    duration: int | None
    done_bytes: int
    total_bytes: int | None
    filename: str | None
    size: int | None
    content_type: str | None
    error: JobError | None
    created: str
    finished: str | None


class NotReady(Exception):
    """The job has no file yet, or never will."""


class Job:
    """One job; its fields change only under the manager's lock, which the
    report methods take themselves (the fetcher calls them from the job's
    thread)."""

    def __init__(
        self,
        job_id: str,
        url: str | None,
        kind: str,
        fmt: str,
        max_duration: int | None,
        directory: Path,
        created: float,
        lock: threading.Lock,
    ) -> None:
        self.id = job_id
        self.url = url  # None: converts an uploaded file
        self.kind = kind
        self.format = fmt
        self.max_duration = max_duration
        self.directory = directory
        self.created = created
        self.state = "queued"
        self.title: str | None = None
        self.duration: int | None = None
        self.done_bytes = 0
        self.total_bytes: int | None = None
        self.filename: str | None = None
        self.size: int | None = None
        self.content_type: str | None = None
        self.error: JobError | None = None
        self.finished: float | None = None
        self.cancel = threading.Event()
        self.settled = False  # the thread is through with it
        self._lock = lock

    # --- what the fetcher reports ---------------------------------------
    def is_cancelled(self) -> bool:
        return self.cancel.is_set()

    def set_state(self, state: str) -> None:
        with self._lock:
            if self.state in ACTIVE:
                self.state = state

    def probed(self, info: Info) -> None:
        duration = info.get("duration")
        title = info.get("title")
        with self._lock:
            self.title = clean_title(title) if isinstance(title, str) else None
            self.duration = round(duration) if isinstance(duration, (int, float)) else None

    def progress(self, done: float, total: float | None) -> None:
        with self._lock:
            self.done_bytes = int(done)
            self.total_bytes = int(total) if total else None

    def to_dict(self) -> JobView:
        return {
            "id": self.id,
            "state": self.state,
            "source": "file" if self.url is None else "link",
            "url": self.url,
            "kind": self.kind,
            "format": self.format,
            "title": self.title,
            "duration": self.duration,
            "done_bytes": self.done_bytes,
            "total_bytes": self.total_bytes,
            "filename": self.filename,
            "size": self.size,
            "content_type": self.content_type,
            "error": self.error,
            "created": _iso(self.created),
            "finished": iso(self.finished),
        }


class JobManager:
    def __init__(
        self,
        fetcher: Fetcher,
        root: Path,
        max_jobs: int,
        keep: float,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.fetcher = fetcher
        self.root = root
        self.max_jobs = max_jobs
        self.keep = keep  # seconds a finished job stays
        self._clock = clock
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}
        self._running = 0
        self._pool = ThreadPoolExecutor(max_workers=max_jobs, thread_name_prefix="job")
        # Probes for the info endpoint, apart from the jobs; at most max_jobs
        # at a time, the API refuses more
        self.probe_pool = ThreadPoolExecutor(max_workers=max_jobs, thread_name_prefix="probe")

    def start(self) -> None:
        """Clears what an earlier run left behind."""
        self.root.mkdir(parents=True, exist_ok=True)
        old = 0
        for entry in self.root.iterdir():
            _remove(entry)
            old += 1
        if old:
            LOGGER.info("Removed %d leftover job directories", old)

    def create(self, url: str, kind: str, fmt: str, max_duration: int | None) -> Job | None:
        """A new job for a link, or None while max_jobs are busy."""
        job = self._add(url, kind, fmt, max_duration)
        if job is not None:
            LOGGER.debug("Job %s: %s", job.id, url)
            self.submit(job)
        return job

    def receive(
        self, kind: str, fmt: str, title: str | None, max_duration: int | None
    ) -> Job | None:
        """A new job for a file that is about to arrive in the job's folder,
        or None while max_jobs are busy. Then either submit or abandon it."""
        return self._add(None, kind, fmt, max_duration, title)

    def submit(self, job: Job) -> None:
        """Hands the job to a thread."""
        job.set_state("queued")
        self._pool.submit(self._run, job)

    def abandon(self, job: Job) -> None:
        """Forgets a job whose file did not arrive."""
        with self._lock:
            self._jobs.pop(job.id, None)
            job.settled = True
        _remove(job.directory)
        LOGGER.info("Job %s: the upload ended early", job.id)

    def _add(
        self,
        url: str | None,
        kind: str,
        fmt: str,
        max_duration: int | None,
        title: str | None = None,
    ) -> Job | None:
        with self._lock:
            if sum(1 for job in self._jobs.values() if not job.settled) >= self.max_jobs:
                return None
            job_id = secrets.token_hex(8)
            job = Job(
                job_id, url, kind, fmt, max_duration, self.root / job_id, self._clock(), self._lock
            )
            job.title = title
            if url is None:
                job.state = "uploading"
            self._jobs[job_id] = job
        LOGGER.info(
            "Job %s: %s %s as %s", job_id, "a file," if url is None else "a link,", kind, fmt
        )
        return job

    def snapshot(self, job_id: str) -> JobView | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return job.to_dict() if job else None

    def snapshots(self) -> list[JobView]:
        with self._lock:
            return [job.to_dict() for job in sorted(self._jobs.values(), key=lambda j: j.created)]

    def file(self, job_id: str) -> tuple[Path, str, str] | None:
        """Path, content type and file name of a done job; None for an
        unknown job, NotReady for one without a file."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            if job.state != "done" or not job.filename:
                raise NotReady(job.state)
            return (
                job.directory / job.filename,
                job.content_type or "application/octet-stream",
                job.filename,
            )

    def delete(self, job_id: str) -> bool:
        """Cancels a running job (its thread cleans up) or removes a finished
        one with its file. False for an unknown job. A job whose thread is
        still finishing counts as running, whatever its state says: the
        thread removes it and its files when it is through."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return False
            if job.settled:
                del self._jobs[job_id]
                directory = job.directory
            else:
                directory = None
                job.cancel.set()
                if job.state != "cancelled":
                    job.state = "cancelled"
                    job.finished = self._clock()
        if directory:
            _remove(directory)
            LOGGER.info("Job %s removed", job_id)
        else:
            LOGGER.info("Job %s cancelled", job_id)
        return True

    def expire(self) -> int:
        """Removes finished jobs older than keep; returns how many."""
        now = self._clock()
        with self._lock:
            gone = [
                job
                for job in self._jobs.values()
                if job.settled and job.finished is not None and now - job.finished >= self.keep
            ]
            for job in gone:
                del self._jobs[job.id]
        for job in gone:
            _remove(job.directory)
        if gone:
            LOGGER.info("Removed %d expired jobs", len(gone))
        return len(gone)

    def shutdown(self) -> None:
        """Cancels every job; running threads stop at yt-dlp's next step, a
        file's conversion at once."""
        with self._lock:
            for job in self._jobs.values():
                job.cancel.set()
        self._pool.shutdown(wait=False, cancel_futures=True)
        self.probe_pool.shutdown(wait=False, cancel_futures=True)

    def running(self) -> int:
        """Job threads that have started and not finished yet."""
        with self._lock:
            return self._running

    # --- the job's thread ------------------------------------------------
    def _run(self, job: Job) -> None:
        started = self._clock()
        with self._lock:
            self._running += 1
        try:
            if job.is_cancelled():
                raise DownloadCancelled("cancelled")
            job.set_state("probing")
            if job.url is None:
                path = convert(
                    job.directory,
                    job.id,
                    job.kind,
                    job.format,
                    job.title,
                    job.max_duration,
                    job,
                    max_size=self.fetcher.max_size,
                    space_left=self.fetcher.space_left,
                )
            else:
                path = self.fetcher.download(
                    job.url, job.kind, job.format, job.max_duration, job.directory, job.id, job
                )
            size = path.stat().st_size
            with self._lock:
                if job.state == "cancelled":
                    raise DownloadCancelled("cancelled")
                job.filename, job.size, job.content_type = path.name, size, content_type(path)
                job.done_bytes, job.total_bytes = size, size
                job.state, job.finished = "done", self._clock()
            LOGGER.info(
                "Job %s done: %s, %d bytes, %.0f s",
                job.id,
                job.content_type,
                size,
                self._clock() - started,
            )
        except DownloadCancelled:
            with self._lock:
                job.state = "cancelled"
                job.finished = job.finished or self._clock()
            LOGGER.debug("Job %s stopped after cancelling", job.id)
        except FetchError as err:
            with self._lock:
                job.state, job.finished = "failed", self._clock()
                job.error = {"code": err.code, "message": err.message}
            LOGGER.warning("Job %s failed (%s): %s", job.id, err.code, err.message)
        except Exception as err:  # a bug; the job still has to end
            LOGGER.exception("Job %s crashed", job.id)
            with self._lock:
                job.state, job.finished = "failed", self._clock()
                job.error = {
                    "code": "convert_failed" if job.url is None else "download_failed",
                    "message": clean_message(str(err) or type(err).__name__),
                }
        finally:
            with self._lock:
                self._running -= 1
                job.settled = True
                keep_entry = job.state != "cancelled"
                if not keep_entry:
                    self._jobs.pop(job.id, None)
            if job.state != "done":
                _remove(job.directory)


def _remove(path: Path) -> None:
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        elif path.exists() or path.is_symlink():
            path.unlink()
    except OSError as err:
        LOGGER.warning("Cannot remove %s: %s", path, err)
