"""Frame timing: exactly from the voice's words, or roughly by each frame's share of the
characters when the words can't be trusted."""

from dataclasses import dataclass
from pathlib import Path

import pytest

from agents.video.frame_timing import (
    END_PADDING_SECONDS,
    WORDLESS_FRAME_SECONDS,
    FrameTimings,
    saved_frame_timings,
    time_and_save_frames,
    time_frames_by_share_of_characters,
    time_frames_from_words,
    time_the_frames,
    timing_note,
)
from agents.video.openrouter_media_client import MediaCallError
from agents.video.video_working_folder import VideoWorkingFolder
from agents.video.voice_transcript import SpokenWord, VoiceTranscript
from agents.video.word_timing import (
    HeardAs,
    TimedScriptWord,
    WordAlignment,
    saved_word_alignment,
)
from core.tracing import NoopRunSpan

NOOP = NoopRunSpan()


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


# --- exact timing from the voice's words (ADR 0037) ---------------------------------------------


def timed(frame: int, text: str, start: float, heard: HeardAs = "exactly") -> TimedScriptWord:
    return TimedScriptWord(frame_number=frame, text=text, start=start, end=start + 0.3, heard=heard)


def alignment(*words: TimedScriptWord, share: float = 1.0) -> WordAlignment:
    return WordAlignment(words=list(words), matched_share=share)


class TestTimingFromWords:
    def test_each_frame_starts_at_its_first_word_and_the_first_at_zero(self) -> None:
        words = alignment(timed(1, "In", 0.2), timed(1, "2023", 0.5), timed(2, "Lions", 3.1))
        timings = time_frames_from_words(["In 2023", "Lions"], words, voice_seconds=5.0)
        assert timings is not None
        assert [(f.start, f.duration) for f in timings.frames] == [(0.0, 3.1), (3.1, 2.4)]
        assert timings.total_seconds == 5.0 + END_PADDING_SECONDS
        assert timings.method == "word_timings"

    def test_a_wordless_frame_takes_its_time_just_before_the_next_frame(self) -> None:
        words = alignment(timed(1, "one", 0.0), timed(3, "three", 6.0))
        timings = time_frames_from_words(["one", "", "three"], words, voice_seconds=8.0)
        assert timings is not None
        assert [(f.start, f.duration) for f in timings.frames] == [
            (0.0, 4.5),
            (4.5, WORDLESS_FRAME_SECONDS),
            (6.0, 2.5),
        ]

    def test_wordless_frames_at_the_end_follow_the_voice(self) -> None:
        words = alignment(timed(1, "one", 0.0))
        timings = time_frames_from_words(["one", ""], words, voice_seconds=3.0)
        assert timings is not None
        assert [(f.start, f.duration) for f in timings.frames] == [(0.0, 3.0), (3.0, 2.0)]

    def test_frames_too_short_to_see_mean_the_words_cant_be_trusted(self) -> None:
        words = alignment(timed(1, "one", 0.0), timed(2, "two", 0.05), timed(3, "x", 4.0))
        assert time_frames_from_words(["one", "two", "x"], words, voice_seconds=5.0) is None

    def test_a_frame_starting_after_the_voice_ends_cant_be_trusted(self) -> None:
        words = alignment(timed(1, "one", 0.0), timed(2, "two", 9.0))
        assert time_frames_from_words(["one", "two"], words, voice_seconds=5.0) is None


@dataclass
class FakeTranscriber:
    transcript: VoiceTranscript | None = None
    error: Exception | None = None
    calls: int = 0

    def transcribe_words(self, audio: bytes, *, audio_format: str, model: str) -> VoiceTranscript:
        self.calls += 1
        if self.error is not None:
            raise self.error
        assert self.transcript is not None
        return self.transcript


def spoken(*words: tuple[str, float]) -> VoiceTranscript:
    return VoiceTranscript(
        words=[SpokenWord(text=t, start=s, end=s + 0.3) for t, s in words], cost_usd=0.0001
    )


VOICEOVERS = ["Lions roar loudly.", "Some have no manes."]
HEARD_WELL = spoken(
    ("Lions", 0.0),
    ("roar", 0.4),
    ("loudly.", 0.8),
    ("Some", 2.0),
    ("have", 2.3),
    ("no", 2.6),
    ("manes.", 2.9),
)


def voiced_folder(tmp_path: Path) -> VideoWorkingFolder:
    folder = VideoWorkingFolder(tmp_path)
    folder.voice_path.write_bytes(b"mp3")
    return folder


class TestTheTimingStep:
    def test_a_well_heard_voice_is_timed_exactly_and_its_words_saved(self, tmp_path: Path) -> None:
        folder = voiced_folder(tmp_path)
        transcriber = FakeTranscriber(HEARD_WELL)
        timings = time_the_frames(VOICEOVERS, 4.0, folder, transcriber=transcriber, trace=NOOP)
        assert timings.method == "word_timings"
        assert timings.frames[1].start == 2.0
        assert timings.matched_share == 1.0
        assert saved_frame_timings(folder, frame_count=2) == timings
        saved_words = saved_word_alignment(folder)
        assert saved_words is not None and len(saved_words.words) == 7

    def test_a_failed_transcription_falls_back_to_rough_timing(self, tmp_path: Path) -> None:
        folder = voiced_folder(tmp_path)
        transcriber = FakeTranscriber(error=MediaCallError("http", "down", 503))
        timings = time_the_frames(VOICEOVERS, 4.0, folder, transcriber=transcriber, trace=NOOP)
        assert timings.method == "share_of_characters"
        assert timings.rough_reason == "the voice couldn't be transcribed"
        assert saved_word_alignment(folder) is None  # so there are no captions

    @pytest.mark.parametrize(
        ("error", "reason"),
        [
            (MediaCallError("credits", "status 402", 402), "OpenRouter is out of credits"),
            (MediaCallError("auth", "status 401", 401), "OpenRouter refused the key"),
        ],
    )
    def test_a_problem_only_the_owner_can_fix_is_named(
        self, tmp_path: Path, error: MediaCallError, reason: str
    ) -> None:
        folder = voiced_folder(tmp_path)
        transcriber = FakeTranscriber(error=error)
        timings = time_the_frames(VOICEOVERS, 4.0, folder, transcriber=transcriber, trace=NOOP)
        assert timings.rough_reason == reason

    def test_any_unexpected_error_also_falls_back(self, tmp_path: Path) -> None:
        folder = voiced_folder(tmp_path)
        transcriber = FakeTranscriber(error=RuntimeError("boom"))
        timings = time_the_frames(VOICEOVERS, 4.0, folder, transcriber=transcriber, trace=NOOP)
        assert timings.method == "share_of_characters"

    def test_fewer_than_70_percent_of_words_heard_falls_back(self, tmp_path: Path) -> None:
        folder = voiced_folder(tmp_path)
        poorly = spoken(("Lions", 0.0), ("roar", 0.4), ("x", 0.8), ("y", 2.0), ("z", 2.3))
        timings = time_the_frames(
            VOICEOVERS, 4.0, folder, transcriber=FakeTranscriber(poorly), trace=NOOP
        )
        assert timings.method == "share_of_characters"
        assert timings.rough_reason == "only 29% of the words were heard as written"
        assert saved_word_alignment(folder) is None

    def test_a_rerun_reuses_the_saved_transcript_instead_of_paying_again(
        self, tmp_path: Path
    ) -> None:
        folder = voiced_folder(tmp_path)
        transcriber = FakeTranscriber(HEARD_WELL)
        time_the_frames(VOICEOVERS, 4.0, folder, transcriber=transcriber, trace=NOOP)
        folder.timing_path.unlink()  # e.g. it stopped before the timings were saved
        again = time_the_frames(VOICEOVERS, 4.0, folder, transcriber=transcriber, trace=NOOP)
        assert transcriber.calls == 1
        assert again.method == "word_timings"

    def test_the_notes_say_how_the_frames_were_timed(self) -> None:
        exact = FrameTimings(frames=[], total_seconds=1.0, method="word_timings", matched_share=0.9)
        rough = FrameTimings(frames=[], total_seconds=1.0, rough_reason="the voice was silent")
        assert timing_note(exact) == "Frames timed exactly from the voice's words (90% heard)"
        assert timing_note(rough) == "Frames timed roughly: the voice was silent"
