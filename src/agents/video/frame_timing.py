"""Step 3, timing: when each frame's picture shows (ADR 0037 and its amendment).

**Exact timing (the normal case).** The finished voice is transcribed with word timings, the
heard words are lined up with the script's words (``word_timing``), and each frame starts at its
first word. The first frame starts at 0; the last holds 0.5 s after the voice. A frame with no
words gets up to 1.5 s just before the next frame (or after the voice, at the end). The word
timings are saved too: the captions are built from them.

**Rough timing (the fallback).** Timing never fails the video. If the transcription fails, or
fewer than 70% of the words were heard as written, or the frames it gives can't be right (a
frame shorter than 0.3 s, or starting after the voice ends), each frame gets its share of the
voice by its share of the characters, and the video is noted "timed roughly". A roughly timed
video has no captions, because a caption must never show a word before it is spoken.

Resuming: ``transcript.json`` is saved straight after the call, so a rerun never pays for it
twice; ``timing.json`` is what the step's "already done" check reads.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ValidationError

from agents.video.openrouter_media_client import MediaCallError
from agents.video.video_working_folder import VideoWorkingFolder, save_text_in_one_piece
from agents.video.voice_transcript import VoiceTranscript
from agents.video.word_timing import (
    VoiceTranscriber,
    WordAlignment,
    align_script_with_transcript,
    script_words_of,
)
from core.config import VIDEO_TRANSCRIPTION_MODEL
from core.llm.errors import ErrorKind
from core.tracing import RunSpan

logger = logging.getLogger(__name__)

WORDLESS_FRAME_SECONDS = 1.5
END_PADDING_SECONDS = 0.5
MIN_FRAME_SECONDS = 0.3  # a frame shorter than this means the word times are wrong
MIN_MATCHED_SHARE = 0.7  # ADR 0037: fewer words heard as written than this, and it's rough
TIMED_ROUGHLY_NOTE = "Frames timed roughly"
COULDNT_TRANSCRIBE = "the voice couldn't be transcribed"
# Problems with the OpenRouter account, which trying again can't fix, are named.
_REASON_BY_ACCOUNT_PROBLEM: dict[ErrorKind, str] = {
    "credits": "OpenRouter is out of credits",
    "auth": "OpenRouter refused the key",
}
FRAMES_DIDNT_FIT = "the words' times didn't give every frame time to be seen"

TimingMethod = Literal["share_of_characters", "word_timings"]


class FrameTime(BaseModel):
    start: float
    duration: float


class FrameTimings(BaseModel):
    """Every frame's start and length, saved as ``timing.json``."""

    frames: list[FrameTime]
    total_seconds: float
    method: TimingMethod = "share_of_characters"
    matched_share: float | None = None  # exact timing: the share of words heard as written
    rough_reason: str | None = None  # rough timing: why the words couldn't be used


def timing_note(timings: FrameTimings) -> str:
    """The run summary's line saying how the frames were timed."""
    if timings.method == "word_timings":
        heard = f" ({timings.matched_share:.0%} heard)" if timings.matched_share is not None else ""
        return f"Frames timed exactly from the voice's words{heard}"
    if timings.rough_reason:
        return f"{TIMED_ROUGHLY_NOTE}: {timings.rough_reason}"
    return TIMED_ROUGHLY_NOTE


# --- rough timing ---------------------------------------------------------------------------------


def time_frames_by_share_of_characters(
    voiceovers: Sequence[str], voice_seconds: float
) -> FrameTimings:
    """Time each frame by its share of the characters spoken, over ``voice_seconds``."""
    character_counts = [len(voiceover.strip()) for voiceover in voiceovers]
    wordless_count = sum(1 for count in character_counts if count == 0)
    spoken_characters = sum(character_counts)
    seconds_for_spoken_frames = max(voice_seconds - wordless_count * WORDLESS_FRAME_SECONDS, 0.0)
    durations: list[float] = []
    for count in character_counts:
        if count == 0 or spoken_characters == 0:
            durations.append(WORDLESS_FRAME_SECONDS)
        else:
            durations.append(seconds_for_spoken_frames * count / spoken_characters)
    if durations:
        durations[-1] += END_PADDING_SECONDS
    return _timings_from_durations(durations)


def _timings_from_durations(durations: Sequence[float]) -> FrameTimings:
    """Lay the frames end to end, to the millisecond, so they add up to the total exactly."""
    frames: list[FrameTime] = []
    start = 0.0
    for duration in durations:
        rounded_end = round(start + duration, 3)
        frames.append(FrameTime(start=start, duration=round(rounded_end - start, 3)))
        start = rounded_end
    return FrameTimings(frames=frames, total_seconds=start)


def time_and_save_frames(
    voiceovers: Sequence[str],
    voice_seconds: float,
    folder: VideoWorkingFolder,
    rough_reason: str | None = None,
) -> FrameTimings:
    """Time the frames roughly and save the timings as ``timing.json``."""
    timings = time_frames_by_share_of_characters(voiceovers, voice_seconds)
    timings = timings.model_copy(update={"rough_reason": rough_reason})
    save_text_in_one_piece(folder.timing_path, timings.model_dump_json(indent=2))
    return timings


# --- exact timing ---------------------------------------------------------------------------------


def time_frames_from_words(
    voiceovers: Sequence[str], alignment: WordAlignment, voice_seconds: float
) -> FrameTimings | None:
    """Each frame starts at its first word; ``None`` when that gives a frame too short to see,
    or one starting after the voice ends (the words can't be right)."""
    first_word_start: dict[int, float] = {}
    for word in alignment.words:
        first_word_start.setdefault(word.frame_number, word.start)
    frame_count = len(voiceovers)
    starts: list[float | None] = [
        first_word_start.get(number) for number in range(1, frame_count + 1)
    ]
    if frame_count == 0 or all(start is None for start in starts):
        return None
    starts[0] = 0.0 if starts[0] is not None else None
    boundaries = _place_wordless_frames(starts, voice_seconds)
    spoken_end = voice_seconds
    trailing_wordless = 0
    while starts[frame_count - 1 - trailing_wordless] is None:
        trailing_wordless += 1
    total = spoken_end + trailing_wordless * WORDLESS_FRAME_SECONDS + END_PADDING_SECONDS
    ends = [*boundaries[1:], total]
    rounded = [round(boundary, 3) for boundary in boundaries]
    rounded_ends = [round(end, 3) for end in ends]
    frames = [
        FrameTime(start=start, duration=round(end - start, 3))
        for start, end in zip(rounded, rounded_ends, strict=True)
    ]
    last_spoken = frame_count - 1 - trailing_wordless
    if rounded[last_spoken] >= voice_seconds - MIN_FRAME_SECONDS:
        return None
    if any(frame.duration < MIN_FRAME_SECONDS for frame in frames):
        return None
    return FrameTimings(
        frames=frames,
        total_seconds=round(total, 3),
        method="word_timings",
        matched_share=round(alignment.matched_share, 3),
    )


def _place_wordless_frames(starts: list[float | None], voice_seconds: float) -> list[float]:
    """Fill in the starts of frames with no words (``None``):
    - before a spoken frame: up to 1.5 s each, just before it (spread evenly from 0 when they
      open the video);
    - after the last spoken frame: 1.5 s each, after the voice."""
    placed: list[float] = []
    index = 0
    while index < len(starts):
        start = starts[index]
        if start is not None:
            placed.append(start)
            index += 1
            continue
        run_end = index
        while run_end < len(starts) and starts[run_end] is None:
            run_end += 1
        run_length = run_end - index
        if run_end == len(starts):  # wordless frames after the voice
            placed.extend(
                voice_seconds + offset * WORDLESS_FRAME_SECONDS for offset in range(run_length)
            )
        else:
            next_start = starts[run_end]
            assert next_start is not None
            if index == 0:
                each = next_start / (run_length + 1)
                placed.extend(offset * each for offset in range(run_length))
                if run_length:
                    placed[0] = 0.0
            else:
                previous = placed[-1]
                each = min(WORDLESS_FRAME_SECONDS, (next_start - previous) / (run_length + 1))
                placed.extend(
                    next_start - (run_length - offset) * each for offset in range(run_length)
                )
        index = run_end
    return placed


# --- the step -------------------------------------------------------------------------------------


def time_the_frames(
    voiceovers: Sequence[str],
    voice_seconds: float,
    folder: VideoWorkingFolder,
    *,
    transcriber: VoiceTranscriber,
    trace: RunSpan,
) -> FrameTimings:
    """Time the frames from the voice's words, or roughly when they can't be trusted, and save
    the timings. Never raises for a transcription problem: timing never fails the video."""
    folder.word_timings_path.unlink(missing_ok=True)  # only an exact timing leaves these
    transcript = _saved_transcript(folder) or _transcribe(folder, voice_seconds, transcriber, trace)
    if isinstance(transcript, _NotTranscribed):
        return time_and_save_frames(voiceovers, voice_seconds, folder, transcript.reason)
    alignment = align_script_with_transcript(script_words_of(voiceovers), transcript.words)
    if alignment.matched_share < MIN_MATCHED_SHARE:
        reason = f"only {alignment.matched_share:.0%} of the words were heard as written"
        return time_and_save_frames(voiceovers, voice_seconds, folder, reason)
    timings = time_frames_from_words(voiceovers, alignment, voice_seconds)
    if timings is None:
        return time_and_save_frames(voiceovers, voice_seconds, folder, FRAMES_DIDNT_FIT)
    save_text_in_one_piece(folder.word_timings_path, alignment.model_dump_json(indent=2))
    save_text_in_one_piece(folder.timing_path, timings.model_dump_json(indent=2))
    return timings


@dataclass(frozen=True)
class _NotTranscribed:
    """The voice couldn't be transcribed, and why, in plain words."""

    reason: str


def _reason_not_transcribed(error: Exception) -> str:
    if isinstance(error, MediaCallError):
        return _REASON_BY_ACCOUNT_PROBLEM.get(error.kind, COULDNT_TRANSCRIBE)
    return COULDNT_TRANSCRIBE


def _saved_transcript(folder: VideoWorkingFolder) -> VoiceTranscript | None:
    try:
        return VoiceTranscript.model_validate_json(folder.transcript_path.read_bytes())
    except (OSError, ValidationError):
        return None


def _transcribe(
    folder: VideoWorkingFolder,
    voice_seconds: float,
    transcriber: VoiceTranscriber,
    trace: RunSpan,
) -> VoiceTranscript | _NotTranscribed:
    """Transcribe the voice inside its own trace stage, and save what was heard. Any failure
    gives its reason instead: the caller falls back to rough timing."""
    with trace.stage(
        "transcribe_voice",
        "span",
        input={"voice_seconds": voice_seconds},
        metadata={"model": VIDEO_TRANSCRIPTION_MODEL},
    ) as span:
        try:
            transcript = transcriber.transcribe_words(
                folder.voice_path.read_bytes(),
                audio_format="mp3",
                model=VIDEO_TRANSCRIPTION_MODEL,
            )
        except Exception as error:  # timing never fails the video (ADR 0037, amended)
            logger.warning("transcribing the voice failed, timing roughly: %s", error)
            span.mark_error(f"{type(error).__name__}: {str(error)[:200]}")
            return _NotTranscribed(_reason_not_transcribed(error))
        span.set_output({"words_heard": len(transcript.words), "cost_usd": transcript.cost_usd})
    save_text_in_one_piece(folder.transcript_path, transcript.model_dump_json(indent=2))
    return transcript


def saved_frame_timings(folder: VideoWorkingFolder, frame_count: int) -> FrameTimings | None:
    """The saved timings, when they are saved, readable and for this many frames."""
    try:
        timings = FrameTimings.model_validate_json(folder.timing_path.read_bytes())
    except (OSError, ValidationError):
        return None
    if len(timings.frames) != frame_count or timings.total_seconds <= 0:
        return None
    return timings
