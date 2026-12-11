"""The video lane: videos are made one at a time, in the order they were asked for, on one
worker thread of their own (apart from the research and script pool).

The worker is a daemon thread, so a server that is stopping never waits long for it: ``stop``
sets the stop flag (the running job sees it within seconds, and the render's process group is
killed), tells ``on_dropped`` about every video still queued, and waits at most
``wait_seconds`` for the running one. If it is still running then, ``on_dropped`` is told about
it too; its own later writes change nothing, as they are guarded on the row still being made.
"""

import logging
import queue
import threading
from collections.abc import Callable

__all__ = ["VideoJob", "VideoLane"]

logger = logging.getLogger(__name__)

# Makes one brief's video; the second argument says whether the server is stopping.
VideoJob = Callable[[str, Callable[[], bool]], None]

_QUEUE_POLL_SECONDS = 0.5


class VideoLane:
    def __init__(self, run_job: VideoJob, on_dropped: Callable[[str], None]) -> None:
        self._run_job = run_job
        self._on_dropped = on_dropped
        self._queue: queue.Queue[str] = queue.Queue()
        self._stopping = threading.Event()
        self._lock = threading.Lock()
        self._running_brief_id: str | None = None
        self._worker: threading.Thread | None = None

    def start(self) -> None:
        self._worker = threading.Thread(target=self._work, name="simone-video", daemon=True)
        self._worker.start()

    def submit(self, brief_id: str) -> None:
        """Queue a brief's video. Raises ``RuntimeError`` when the lane isn't running."""
        with self._lock:
            if self._worker is None or self._stopping.is_set():
                raise RuntimeError("the video lane isn't running")
            self._queue.put(brief_id)

    def is_stopping(self) -> bool:
        return self._stopping.is_set()

    def stop(self, wait_seconds: float) -> None:
        with self._lock:
            self._stopping.set()
        for brief_id in self._drain():
            self._on_dropped(brief_id)
        worker = self._worker
        if worker is not None:
            worker.join(timeout=wait_seconds)
            running = self._running_brief_id
            if worker.is_alive() and running is not None:
                logger.warning("video %s was still being made at shutdown", running)
                self._on_dropped(running)

    def _drain(self) -> list[str]:
        dropped: list[str] = []
        while True:
            try:
                dropped.append(self._queue.get_nowait())
            except queue.Empty:
                return dropped

    def _work(self) -> None:
        while not self._stopping.is_set():
            try:
                brief_id = self._queue.get(timeout=_QUEUE_POLL_SECONDS)
            except queue.Empty:
                continue
            if self._stopping.is_set():
                self._on_dropped(brief_id)
                continue
            self._running_brief_id = brief_id
            try:
                self._run_job(brief_id, self._stopping.is_set)
            except Exception:
                logger.exception("video job for brief %s crashed", brief_id)
            finally:
                self._running_brief_id = None
