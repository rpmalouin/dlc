"""The queue: N worker threads, one authoritative writer of job state.

Slot release lives inside the worker's own `finally`, never in a request handler, so a
client that disconnects cannot consume a slot permanently (the old wrapper's leak).
"""

from __future__ import annotations

import queue as queuelib
import re
import threading
import time
from typing import Any

from . import engine
from .config import Config
from .jobs import Job, Store

TRANSIENT = re.compile(
    r"(HTTP Error (403|429|5\d\d)|timed out|Connection reset|IncompleteRead|Temporary failure|"
    r"Unable to download webpage|Read timed out)",
    re.IGNORECASE,
)

_SENTINEL = object()


def is_transient(message: str) -> bool:
    return bool(TRANSIENT.search(message or ""))


class Worker(threading.Thread):
    def __init__(self, index: int, coordinator: Coordinator):
        super().__init__(name=f"dlc-worker-{index}", daemon=True)
        self.coordinator = coordinator
        self.cfg: Config = coordinator.cfg
        self.store: Store = coordinator.store

    def run(self) -> None:  # pragma: no cover - exercised through the coordinator
        while True:
            item = self.coordinator._queue.get()
            try:
                if item is _SENTINEL:
                    return
                self._execute(item)
            finally:
                self.coordinator._queue.task_done()

    def _execute(self, job_id: str) -> None:
        job = self.store.get(job_id)
        if job is None or job.state in ("cancelled", "done"):
            return
        cancel = self.coordinator.cancel_event(job_id)
        attempts = job.attempts
        while True:
            attempts += 1
            self.store.update(job_id, state="downloading", attempts=attempts, error=None, progress={})
            logger = engine.JobLogger()
            last_write = {"at": 0.0}

            def on_progress(event: dict[str, Any], last_write: dict[str, float] = last_write) -> None:
                state = event.get("state")
                now = time.monotonic()
                # Postprocessing transitions are rare and meaningful; byte progress is
                # throttled so a fast download does not turn into thousands of writes.
                if state != "postprocessing" and now - last_write["at"] < 0.4:
                    return
                last_write["at"] = now
                if state == "postprocessing":
                    # The postprocessor event carries no byte counters; keep the ones the
                    # transfer reported so the finished job still shows what it downloaded.
                    current = self.store.get(job_id)
                    carried = {
                        key: value
                        for key, value in ((current.progress if current else None) or {}).items()
                        if key in ("downloaded_bytes", "total_bytes", "total_bytes_estimate", "filename")
                    }
                    carried.update(event)
                    event = carried
                fields: dict[str, Any] = {"progress": event}
                if state:
                    fields["state"] = state
                self.store.update(job_id, **fields)

            try:
                result = engine.run_job(
                    self.cfg, job_id, job.url, job.options, on_progress, cancel, logger
                )
            except engine.DownloadCancelled:
                self.store.update(job_id, state="cancelled", error="cancelled by request")
                return
            except engine.DownloadError as exc:
                message = str(exc)
                if is_transient(message) and attempts <= self.cfg.retry_transient and not cancel.is_set():
                    time.sleep(self.cfg.retry_delay)
                    continue
                self.store.update(job_id, state="failed", error=message.splitlines()[0][:500])
                return
            except engine.YoutubeDLError as exc:
                self.store.update(
                    job_id, state="failed", error=f"{type(exc).__name__}: {str(exc)[:400]}"
                )
                return
            except Exception as exc:  # noqa: BLE001 - a job must never kill its worker
                self.store.update(
                    job_id, state="failed", error=f"{type(exc).__name__}: {str(exc)[:400]}"
                )
                return

            # `ignoreerrors='only_download'` turns per-item failures into log lines instead
            # of exceptions, so the engine's own errors decide the outcome when no file landed.
            last_error = result.errors[-1] if result.errors else None
            if last_error and not result.outfile:
                if is_transient(last_error) and attempts <= self.cfg.retry_transient and not cancel.is_set():
                    time.sleep(self.cfg.retry_delay)
                    continue
                self.store.update(job_id, state="failed", error=last_error[:500])
                return
            self.store.update(job_id, state="done", outfile=result.outfile, error=last_error)
            return


class Coordinator:
    """Owns the queue, the cancel flags and the worker pool."""

    def __init__(self, cfg: Config, store: Store):
        if not store.writable:
            raise ValueError("the coordinator needs a writable store")
        self.cfg = cfg
        self.store = store
        self._queue: queuelib.Queue = queuelib.Queue()
        self._cancels: dict[str, threading.Event] = {}
        self._lock = threading.Lock()
        self._workers: list[Worker] = []
        self._started = False

    # ---- lifecycle ---------------------------------------------------------
    def start(self) -> None:
        if self._started:
            return
        for index in range(self.cfg.max_concurrent):
            worker = Worker(index, self)
            worker.start()
            self._workers.append(worker)
        self._started = True

    def stop(self, timeout: float = 5.0) -> None:
        if not self._started:
            return
        for _ in self._workers:
            self._queue.put(_SENTINEL)
        for worker in self._workers:
            worker.join(timeout=timeout)
        self._workers.clear()
        self._started = False

    # ---- queue -------------------------------------------------------------
    def submit(self, url: str, options: dict[str, Any] | None = None) -> Job:
        clean = engine.validate_url(url, self.cfg.allow_private, self.cfg.allowed_hosts)
        job = self.store.add(clean, options or {})
        with self._lock:
            self._cancels[job.id] = threading.Event()
        self._queue.put(job.id)
        return job

    def cancel(self, job_id: str) -> bool:
        job = self.store.get(job_id)
        if job is None or job.finished:
            return False
        with self._lock:
            event = self._cancels.get(job_id)
        if event is not None:
            event.set()
            return True
        if job.state == "queued":
            self.store.update(job_id, state="cancelled", error="cancelled before it started")
            return True
        return False

    def cancel_event(self, job_id: str) -> threading.Event:
        with self._lock:
            event = self._cancels.get(job_id)
            if event is None:
                event = threading.Event()
                self._cancels[job_id] = event
            return event

    def depth(self) -> int:
        return self._queue.qsize()
