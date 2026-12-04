"""The simple timing: each frame gets its share of the voice by its share of the characters."""

from pathlib import Path

import pytest

from simone.video.frame_timing import (
    END_PADDING_SECONDS,
    WORDLESS_FRAME_SECONDS,
    saved_frame_timings,
    time_and_save_frames,
    time_frames_by_share_of_characters,
)
from simone.video.video_working_folder import VideoWorkingFolder


def test_frames_share_the_voice_by_their_characters() -> None:
    timings = time_frames_by_share_of_characters(["a" * 10, "b" * 30], voice_seconds=8.0)
    assert [(f.start, f.duration) for f in timings.frames] == [(0.0, 2.0), (2.0, 6.5)]
    assert timings.total_seconds == 8.5  # the last frame holds 0.5 s after the voice ends


def test_frames_follow_on_with_no_gaps() -> None:
    timings = time_frames_by_share_of_characters(["one two", "three", "four five six"], 10.0)
    for before, after in zip(timings.frames, timings.frames[1:], strict=False):
        assert after.start == pytest.approx(before.start + before.duration)
    last = timings.frames[-1]
    assert last.start + last.duration == pytest.approx(timings.total_seconds)
    assert timings.total_seconds == pytest.approx(10.0 + END_PADDING_SECONDS)


def test_a_frame_with_no_words_gets_one_and_a_half_seconds() -> None:
    timings = time_frames_by_share_of_characters(["a" * 10, "   ", "b" * 10], voice_seconds=11.5)
    durations = [f.duration for f in timings.frames]
    assert durations[1] == WORDLESS_FRAME_SECONDS
    assert durations[0] == pytest.approx(5.0)  # the spoken frames share what is left
    assert durations[2] == pytest.approx(5.0 + END_PADDING_SECONDS)
    assert timings.total_seconds == pytest.approx(11.5 + END_PADDING_SECONDS)


def test_a_script_with_no_words_at_all_never_divides_by_zero() -> None:
    timings = time_frames_by_share_of_characters(["", ""], voice_seconds=0.0)
    assert [f.duration for f in timings.frames] == [1.5, 2.0]


def test_wordless_frames_longer_than_the_voice_still_get_their_time() -> None:
    timings = time_frames_by_share_of_characters(["", "", "", "hi"], voice_seconds=1.0)
    assert [f.duration for f in timings.frames][:3] == [1.5, 1.5, 1.5]
    assert timings.frames[3].duration > 0


def test_the_method_is_recorded() -> None:
    timings = time_frames_by_share_of_characters(["hi"], voice_seconds=1.0)
    assert timings.method == "share_of_characters"


def test_the_timings_are_saved_and_read_back(tmp_path: Path) -> None:
    folder = VideoWorkingFolder(tmp_path)
    timings = time_and_save_frames(["one", "two"], 4.0, folder)
    assert saved_frame_timings(folder, frame_count=2) == timings


def test_timings_for_another_number_of_frames_are_not_reused(tmp_path: Path) -> None:
    folder = VideoWorkingFolder(tmp_path)
    time_and_save_frames(["one", "two"], 4.0, folder)
    assert saved_frame_timings(folder, frame_count=3) is None


def test_no_saved_timings(tmp_path: Path) -> None:
    assert saved_frame_timings(VideoWorkingFolder(tmp_path), frame_count=2) is None
