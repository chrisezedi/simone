"""Lining up the script's words with the words speech-to-text heard (ADR 0037, amended).

The transcript and the script rarely agree word for word: Whisper writes "Lyons" for "Lions",
"twelve" for "12", or adds a "Thank you" over silence. So both are reduced to normalised words
(lower case, letters and digits only) and ``difflib.SequenceMatcher`` finds the longest runs that
agree. Then every script word gets a time, and says how sure that time is:

- ``exactly``: the same word was heard; it takes the heard word's start and end.
- ``as_another_word``: a stretch of script words was heard as the same number of other words
  ("Lions" as "Lyons"); each takes the time of the word in its place.
- ``estimated``: a stretch was heard as a different number of words ("12" as "twelve whole");
  its words share the time those heard words took, by their share of the characters. A word
  that was never heard at all is put at the next heard word's start, so it is late rather than
  early: captions must never show a word before it is spoken.

The words always keep the script's spelling, so captions show what was written. How many words
were heard exactly (``matched_share``) decides whether the timing can be trusted (70% or more).
"""

import difflib
import re
from collections.abc import Sequence
from typing import Literal, Protocol

from pydantic import BaseModel, ValidationError

from simone.video.video_working_folder import VideoWorkingFolder
from simone.video.voice_transcript import SpokenWord, VoiceTranscript

HeardAs = Literal["exactly", "as_another_word", "estimated"]
_NOT_LETTER_OR_DIGIT = re.compile(r"[\W_]+")


class VoiceTranscriber(Protocol):
    """Hears the voice's words with their times (``OpenRouterMediaClient``); tests pass a fake."""

    def transcribe_words(
        self, audio: bytes, *, audio_format: str, model: str
    ) -> VoiceTranscript: ...


class ScriptWord(BaseModel):
    frame_number: int  # 1-based
    text: str  # as written in the script, punctuation included


class TimedScriptWord(BaseModel):
    frame_number: int
    text: str
    start: float  # seconds from the start of the voice
    end: float
    heard: HeardAs


class WordAlignment(BaseModel):
    """Every script word with its time, saved as ``word-timings.json``."""

    words: list[TimedScriptWord]
    matched_share: float  # the share of script words heard exactly, 0 to 1


def normalised_word(text: str) -> str:
    """ "Nigeria's" -> "nigerias", "2023," -> "2023", "$1.5" -> "15": only letters and digits,
    lower case, so punctuation and capitals never stop two words matching."""
    return _NOT_LETTER_OR_DIGIT.sub("", text).lower()


def script_words_of(voiceovers: Sequence[str]) -> list[ScriptWord]:
    """The script's spoken words, in order, each with its frame. A token with nothing to say
    (a dash on its own) is left out: it is never heard, so it can't be timed or shown."""
    words: list[ScriptWord] = []
    for frame_number, voiceover in enumerate(voiceovers, start=1):
        for token in voiceover.split():
            if normalised_word(token):
                words.append(ScriptWord(frame_number=frame_number, text=token))
    return words


def align_script_with_transcript(
    script_words: Sequence[ScriptWord], spoken_words: Sequence[SpokenWord]
) -> WordAlignment:
    """Give every script word a time from the transcript (see the module docstring)."""
    matcher = difflib.SequenceMatcher(
        a=[normalised_word(word.text) for word in script_words],
        b=[normalised_word(word.text) for word in spoken_words],
        autojunk=False,
    )
    timed: list[TimedScriptWord] = []
    exactly_heard = 0
    for operation, script_from, script_to, spoken_from, spoken_to in matcher.get_opcodes():
        stretch = script_words[script_from:script_to]
        heard_stretch = spoken_words[spoken_from:spoken_to]
        if operation == "insert":
            continue  # heard but not in the script (e.g. "Thank you" over silence)
        if operation == "equal":
            exactly_heard += len(stretch)
            timed.extend(
                _timed(w, s.start, s.end, "exactly")
                for w, s in zip(stretch, heard_stretch, strict=True)
            )
        elif operation == "replace" and len(stretch) == len(heard_stretch):
            timed.extend(
                _timed(w, s.start, s.end, "as_another_word")
                for w, s in zip(stretch, heard_stretch, strict=True)
            )
        elif operation == "replace":
            span_start, span_end = heard_stretch[0].start, heard_stretch[-1].end
            timed.extend(_shared_by_characters(stretch, span_start, span_end))
        else:  # "delete": never heard, so shown with the next heard word, never before it
            next_heard = _next_heard_start(spoken_words, spoken_from)
            timed.extend(_timed(w, next_heard, next_heard, "estimated") for w in stretch)
    share = exactly_heard / len(script_words) if script_words else 0.0
    return WordAlignment(words=_never_backwards(timed), matched_share=share)


def _timed(word: ScriptWord, start: float, end: float, heard: HeardAs) -> TimedScriptWord:
    return TimedScriptWord(
        frame_number=word.frame_number, text=word.text, start=start, end=end, heard=heard
    )


def _shared_by_characters(
    stretch: Sequence[ScriptWord], span_start: float, span_end: float
) -> list[TimedScriptWord]:
    """Spread a stretch of script words over the time its heard words took, by characters."""
    lengths = [max(len(normalised_word(word.text)), 1) for word in stretch]
    total = sum(lengths)
    span = max(span_end - span_start, 0.0)
    timed: list[TimedScriptWord] = []
    characters_before = 0
    for word, length in zip(stretch, lengths, strict=True):
        start = span_start + span * characters_before / total
        characters_before += length
        end = span_start + span * characters_before / total
        timed.append(_timed(word, start, end, "estimated"))
    return timed


def _next_heard_start(spoken_words: Sequence[SpokenWord], index: int) -> float:
    if index < len(spoken_words):
        return spoken_words[index].start
    return spoken_words[-1].end if spoken_words else 0.0


def _never_backwards(words: list[TimedScriptWord]) -> list[TimedScriptWord]:
    """A word never starts before the one before it (a transcript can overlap its words)."""
    steady: list[TimedScriptWord] = []
    latest_start = 0.0
    for word in words:
        start = max(word.start, latest_start)
        steady.append(word.model_copy(update={"start": start, "end": max(word.end, start)}))
        latest_start = start
    return steady


def saved_word_alignment(folder: VideoWorkingFolder) -> WordAlignment | None:
    """The saved word timings, when they are saved and readable. Only an exact timing saves
    them, so ``None`` also means "no captions"."""
    try:
        return WordAlignment.model_validate_json(folder.word_timings_path.read_bytes())
    except (OSError, ValidationError):
        return None
