"""Step 2, voicing: the whole script in one text-to-speech call, saved as ``voice.mp3``.

One call, so the voice flows naturally across frames; there is no split-and-join fallback
(owner, 2026-12-03): if the voice service refuses, Voicing fails with a plain reason. The audio
is checked before it is saved: it must open, and its length must be plausible for the script
(about 10-25 characters a second).
"""

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from simone.config import VideoVoice
from simone.llm.errors import ErrorKind
from simone.tracing import RunSpan
from simone.video.media_checks import ProbedMedia, voice_problem
from simone.video.openrouter_media_client import MediaCallError
from simone.video.video_steps import VideoStepError
from simone.video.video_working_folder import (
    VideoWorkingFolder,
    move_into_place,
    partial_path_for,
    save_bytes_in_one_piece,
)

logger = logging.getLogger(__name__)

COULDNT_VOICE = "Couldn't voice the script"
_REASON_BY_ERROR: dict[ErrorKind, str] = {
    "bad_request": "the voice service refused it (it may be too long for the voice service)",
    "refusal": "the voice service refused it",
    "credits": "OpenRouter is out of credits",
    "auth": "OpenRouter refused the key",
    "timeout": "the voice service took too long",
    "http": "the voice service didn't answer",
    "provider_error": "the voice service had an error",
    "empty": "the voice service sent no audio",
}


class Narrator(Protocol):
    """Voices text (``OpenRouterMediaClient``); tests pass a fake."""

    def speak(self, text: str, voice: VideoVoice) -> bytes: ...


def saved_voice_seconds(
    narration: str, folder: VideoWorkingFolder, probe: Callable[[Path], ProbedMedia | None]
) -> float | None:
    """The saved voice's length, when it is saved and passes its check."""
    if not folder.voice_path.is_file():
        return None
    probed = probe(folder.voice_path)
    seconds = probed.duration_seconds if probed is not None else None
    if voice_problem(seconds, character_count=len(narration)) is not None:
        return None
    return seconds


def voice_the_script(
    narration: str,
    folder: VideoWorkingFolder,
    *,
    narrator: Narrator,
    voice: VideoVoice,
    probe: Callable[[Path], ProbedMedia | None],
    trace: RunSpan,
) -> float:
    """Voice ``narration``, check it and save it as ``voice.mp3``; returns its length. Whatever
    was made from an earlier voice is removed first, so the later steps redo it."""
    folder.remove_what_was_made_from_the_voice()
    with trace.stage(
        "voice",
        "span",
        input={"characters": len(narration), "voice": voice.voice},
        metadata={"model": voice.model},
    ) as span:
        try:
            audio = narrator.speak(narration, voice)
        except MediaCallError as media_error:
            logger.error("voicing failed: %s", media_error)
            span.mark_error(f"{media_error.kind} ({media_error.status})")
            reason = _REASON_BY_ERROR.get(media_error.kind, "the voice service failed")
            raise VideoStepError("voicing", f"{COULDNT_VOICE}: {reason}") from None
        span.set_output(
            {"bytes": len(audio), "cost_usd": len(narration) * voice.price_per_character_usd}
        )
    unchecked = partial_path_for(folder.voice_path)
    save_bytes_in_one_piece(unchecked, audio)
    probed = probe(unchecked)
    seconds = probed.duration_seconds if probed is not None else None
    problem = voice_problem(seconds, character_count=len(narration))
    if problem is not None or seconds is None:
        unchecked.unlink(missing_ok=True)
        raise VideoStepError("voicing", f"{COULDNT_VOICE}: {problem}", folder.voice_path)
    move_into_place(unchecked, folder.voice_path)
    return seconds
