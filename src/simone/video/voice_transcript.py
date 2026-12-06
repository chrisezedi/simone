"""What speech-to-text heard in the finished voice: each word and when it was said (ADR 0037).

Kept in its own small module so the OpenRouter client (which makes the call) and the word timing
(which aligns the words with the script) can share it without importing each other.
"""

from pydantic import BaseModel


class SpokenWord(BaseModel):
    """One word as the transcription heard it, e.g. "2023," from 0.18 s to 1.92 s."""

    text: str
    start: float  # seconds from the start of the voice
    end: float


class VoiceTranscript(BaseModel):
    """Every word heard, in order, and what the call cost (``None`` when it wasn't reported)."""

    words: list[SpokenWord]
    cost_usd: float | None = None
