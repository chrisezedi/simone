"""The video lane: one video at a time, in order, and a shutdown that never waits long."""

import threading
import time
from collections.abc import Callable

import pytest

from simone.api.video_lane import VideoLane


def wait_for(condition: Callable[[], bool], seconds: float = 5.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


class Jobs:
    def __init__(self) -> None:
        self.started: list[str] = []
        self.finished: list[str] = []
        self.running_at_once = 0
        self.most_at_once = 0
        self.release = threading.Event()
        self.dropped: list[str] = []

    def run(self, brief_id: str, server_is_stopping: Callable[[], bool]) -> None:
        self.started.append(brief_id)
        self.running_at_once += 1
        self.most_at_once = max(self.most_at_once, self.running_at_once)
        while not self.release.is_set() and not server_is_stopping():
            time.sleep(0.01)
        self.running_at_once -= 1
        self.finished.append(brief_id)


def test_videos_are_made_one_at_a_time_in_order() -> None:
    jobs = Jobs()
    lane = VideoLane(jobs.run, jobs.dropped.append)
    lane.start()
    for brief_id in ("a", "b", "c"):
        lane.submit(brief_id)
    wait_for(lambda: jobs.started == ["a"])
    jobs.release.set()
    wait_for(lambda: jobs.finished == ["a", "b", "c"])
    assert jobs.most_at_once == 1
    lane.stop(wait_seconds=1.0)
    assert jobs.dropped == []


def test_stopping_tells_the_running_job_and_drops_the_queued_ones() -> None:
    jobs = Jobs()
    lane = VideoLane(jobs.run, jobs.dropped.append)
    lane.start()
    lane.submit("a")
    lane.submit("b")
    wait_for(lambda: jobs.started == ["a"])
    lane.stop(wait_seconds=2.0)
    assert jobs.finished == ["a"]  # it saw the stop flag and ended
    assert jobs.dropped == ["b"]


def test_a_job_that_ignores_the_stop_is_dropped_after_the_wait() -> None:
    dropped: list[str] = []
    started = threading.Event()

    def stubborn(brief_id: str, server_is_stopping: Callable[[], bool]) -> None:
        started.set()
        time.sleep(2.0)

    lane = VideoLane(stubborn, dropped.append)
    lane.start()
    lane.submit("a")
    started.wait(timeout=2)
    began = time.monotonic()
    lane.stop(wait_seconds=0.2)
    assert time.monotonic() - began < 1.5
    assert dropped == ["a"]


def test_a_crashing_job_doesnt_stop_the_lane() -> None:
    finished: list[str] = []

    def job(brief_id: str, server_is_stopping: Callable[[], bool]) -> None:
        if brief_id == "a":
            raise RuntimeError("boom")
        finished.append(brief_id)

    lane = VideoLane(job, lambda brief_id: None)
    lane.start()
    lane.submit("a")
    lane.submit("b")
    wait_for(lambda: finished == ["b"])
    lane.stop(wait_seconds=1.0)


def test_nothing_is_queued_once_it_is_stopping_or_before_it_starts() -> None:
    lane = VideoLane(lambda brief_id, stopping: None, lambda brief_id: None)
    with pytest.raises(RuntimeError):
        lane.submit("a")
    lane.start()
    lane.stop(wait_seconds=1.0)
    with pytest.raises(RuntimeError):
        lane.submit("a")
