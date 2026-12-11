"""OpenRouter calls the structured-chat client can't make: the voice, its transcript and the AI
pictures.

- **Voice:** one call to ``/audio/speech`` through the OpenAI SDK, MP3 asked for explicitly
  (the default is raw PCM). It returns no usage, so its cost is characters x the price per
  character.
- **AI picture:** a chat call with ``modalities: ["image", "text"]`` and a 9:16 ``image_config``
  (the hand-run experiment's shape). The picture comes back as a base64 data URL. Sent with
  httpx2 rather than the OpenAI SDK, so the Langfuse wrapper doesn't upload the picture as a
  generation; the step traces it with a hand-written span instead.

- **Cut-out** (3D videos): one ``/images`` call to Seedream with a transparent background, PNG,
  base64 back. A later version of the same subject sends the first picture as its reference so
  the two match. The answer must be a PNG with an alpha channel, or it counts as a failed try.

- **Card image** (editorial-stack videos): the same ``/images`` call, opaque, 3:2, PNG, for a
  photo card with no fitting real photo.

- **Card clip** (editorial-stack videos): OpenRouter's video API, which makes a clip over a few
  minutes: ``start_card_clip`` sends the prompt (silent, 720p, 16:9) and returns the job's id,
  ``card_clip_state`` says whether it is working, done (with its cost) or failed, and
  ``download_card_clip`` fetches the MP4. Live-checked 2026-12-10: Veo 3.1 Lite made a 4 s
  1280x720 24 fps clip in about 3 minutes for $0.12.

- **Transcript with word timings** (ADR 0037): one ``/audio/transcriptions`` call with the voice
  as base64 JSON, ``response_format: verbose_json`` and ``timestamp_granularities: ["word"]``
  (OpenRouter's STT API). Sent with httpx2 like the picture; its ``usage.cost`` is the cost.

All three use the LLM client's retry rules (``call_with_retry_rules``), not a second policy, and add
their cost to the current meter. Errors never carry the API key or a response body.
"""

import base64
import binascii
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

import httpx2
import openai
from pydantic import BaseModel, ValidationError

from simone.config import VideoVoice
from simone.costs import add_cost
from simone.llm.client import (
    BASE_URL,
    CallFailure,
    call_with_retry_rules,
    failure_for_openai_error,
    failure_for_status,
    retry_after_seconds,
)
from simone.llm.errors import ErrorKind
from simone.video.voice_transcript import SpokenWord, VoiceTranscript

logger = logging.getLogger(__name__)

SPEECH_TIMEOUT_SECONDS = 300.0
TRANSCRIPTION_TIMEOUT_SECONDS = 180.0
PICTURE_TIMEOUT_SECONDS = 180.0
DETAIL_LIMIT = 300
CLIP_TIMEOUT_SECONDS = 120.0  # one request: a start, a status or the download
CLIP_RESOLUTION = "720p"
CLIP_ASPECT_RATIO = "16:9"  # the card (920x640) shows the middle of it
CLIP_FAILED_STATUSES = frozenset({"failed", "cancelled", "expired"})


class MediaCallError(Exception):
    """A failed voice or picture call, after the retries. ``detail`` is short and safe."""

    def __init__(self, kind: ErrorKind, detail: str, status: int | None) -> None:
        super().__init__(f"openrouter media: {kind} ({status}): {detail}")
        self.kind = kind
        self.detail = detail
        self.status = status


@dataclass(frozen=True)
class GeneratedPicture:
    data: bytes
    mime_type: str
    cost_usd: float | None


ClipJobStatus = Literal["working", "done", "failed"]


@dataclass(frozen=True)
class ClipJobState:
    """Where a clip job is: still being made, done (with what it cost, when OpenRouter says),
    or failed (``detail`` says why)."""

    status: ClipJobStatus
    cost_usd: float | None = None
    detail: str = ""


class _Lenient(BaseModel):
    model_config = {"extra": "ignore"}


class _ErrorBody(_Lenient):
    code: int | str | None = None
    message: str | None = None


class _ImageUrl(_Lenient):
    url: str | None = None


class _Image(_Lenient):
    image_url: _ImageUrl | None = None


class _PictureMessage(_Lenient):
    images: list[_Image] | None = None
    refusal: str | None = None


class _PictureChoice(_Lenient):
    finish_reason: str | None = None
    message: _PictureMessage | None = None
    error: _ErrorBody | None = None


class _CostDetails(_Lenient):
    upstream_inference_cost: float | None = None


class _PictureUsage(_Lenient):
    cost: float | None = None
    is_byok: bool | None = None
    cost_details: _CostDetails | None = None


class _PictureEnvelope(_Lenient):
    choices: list[_PictureChoice] | None = None
    error: _ErrorBody | None = None
    usage: _PictureUsage | None = None


class _ImageData(_Lenient):
    b64_json: str | None = None
    media_type: str | None = None


class _ImagesEnvelope(_Lenient):
    data: list[_ImageData] | None = None
    usage: _PictureUsage | None = None
    error: _ErrorBody | None = None


class _ClipStarted(_Lenient):
    id: str = ""


class _ClipError(_Lenient):
    message: str = ""


class _ClipJob(_Lenient):
    """The poll reply (live 2026-12-10: ``status``, ``status_detail``, and once completed
    ``unsigned_urls`` and ``usage``). A failed job's reason may come as ``error`` (text or an
    object with a message) or as ``status_detail``; either shape is read."""

    status: str = ""
    status_detail: str | None = None
    error: str | _ClipError | None = None
    usage: _PictureUsage | None = None

    def failure_reason(self) -> str:
        if isinstance(self.error, _ClipError) and self.error.message:
            return self.error.message
        if isinstance(self.error, str) and self.error:
            return self.error
        return self.status_detail or "no reason given"


class _TranscribedWord(_Lenient):
    word: str
    start: float
    end: float
    type: str | None = None  # "audio_event" marks a non-speech sound, not a word


class _TranscriptionUsage(_Lenient):
    cost: float | None = None


class _TranscriptionEnvelope(_Lenient):
    words: list[_TranscribedWord] | None = None
    usage: _TranscriptionUsage | None = None
    error: _ErrorBody | None = None


def _embedded_failure(error: _ErrorBody) -> CallFailure:
    code = error.code
    if isinstance(code, str) and code.isdigit():
        code = int(code)
    if isinstance(code, int):
        return failure_for_status(code, "error in a 200 response")
    return CallFailure("provider_error", "error in a 200 response", 200, "transient")


def _picture_cost(usage: _PictureUsage | None) -> float | None:
    if usage is None:
        return None
    if usage.is_byok is True:
        return usage.cost_details.upstream_inference_cost if usage.cost_details else None
    return usage.cost


def _decode_data_url(url: str) -> tuple[str, bytes] | None:
    """``data:image/jpeg;base64,...`` -> ("image/jpeg", bytes); ``None`` if it isn't one."""
    header, separator, payload = url.partition(",")
    if not separator or not header.startswith("data:") or not header.endswith(";base64"):
        return None
    try:
        return header[len("data:") : -len(";base64")], base64.b64decode(payload, validate=True)
    except binascii.Error:
        return None


def _read_picture_response(response: httpx2.Response) -> GeneratedPicture | CallFailure:
    if response.status_code != 200:
        delay = retry_after_seconds(response.headers)
        return failure_for_status(response.status_code, f"status {response.status_code}", delay)
    try:
        envelope = _PictureEnvelope.model_validate_json(response.content)
    except ValidationError:
        return CallFailure("provider_error", "unreadable response body", 200, "transient")
    if envelope.error is not None:
        return _embedded_failure(envelope.error)
    if not envelope.choices:
        return CallFailure("empty", "response has no choices", 200, "transient")
    choice = envelope.choices[0]
    if choice.error is not None:
        return _embedded_failure(choice.error)
    if choice.finish_reason == "content_filter":
        return CallFailure("refusal", "blocked by content filter", 200, "never")
    message = choice.message or _PictureMessage()
    image_urls = [image.image_url.url for image in message.images or [] if image.image_url]
    decoded = _decode_data_url(image_urls[0]) if image_urls and image_urls[0] else None
    if decoded is None:
        kind: ErrorKind = "refusal" if message.refusal else "empty"
        # A model answer with no picture is one try; the caller decides whether to try again.
        return CallFailure(kind, "no picture in the answer", 200, "never")
    mime_type, data = decoded
    return GeneratedPicture(data=data, mime_type=mime_type, cost_usd=_picture_cost(envelope.usage))


PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PNG_COLOUR_TYPES_WITH_ALPHA = (4, 6)  # grey + alpha, RGB + alpha
CUTOUT_ASPECT_RATIO = "3:4"
CUTOUT_RESOLUTION = "1.5K"
# The stage's place photo: wide, so it can wrap round the stand (ADR 0054).
BACKDROP_ASPECT_RATIO = "21:9"
# An editorial-stack card's AI image (the card is 920x640). Seedream 5.5's sizes, from
# OpenRouter's /images/models/bytedance-seed/seedream-5-5/endpoints (checked 2026-12-09), include
# 3:2 but not 1.44.
CARD_IMAGE_ASPECT_RATIO = "3:2"


def png_has_alpha(data: bytes) -> bool:
    """Whether a PNG can have see-through pixels: its IHDR colour type, byte 25 of the file."""
    return (
        data.startswith(PNG_SIGNATURE)
        and data[12:16] == b"IHDR"
        and len(data) > 25
        and data[25] in PNG_COLOUR_TYPES_WITH_ALPHA
    )


def _read_images_response(
    response: httpx2.Response, *, needs_see_through: bool
) -> GeneratedPicture | CallFailure:
    if response.status_code != 200:
        delay = retry_after_seconds(response.headers)
        return failure_for_status(response.status_code, f"status {response.status_code}", delay)
    try:
        envelope = _ImagesEnvelope.model_validate_json(response.content)
    except ValidationError:
        return CallFailure("provider_error", "unreadable response body", 200, "transient")
    if envelope.error is not None:
        return _embedded_failure(envelope.error)
    first = envelope.data[0] if envelope.data else None
    try:
        data = base64.b64decode(first.b64_json, validate=True) if first and first.b64_json else b""
    except binascii.Error:
        data = b""
    if not data:
        return CallFailure("empty", "no picture in the answer", 200, "never")
    if needs_see_through and not png_has_alpha(data):
        return CallFailure("empty", "the picture has no see-through background", 200, "never")
    return GeneratedPicture(
        data=data, mime_type="image/png", cost_usd=_picture_cost(envelope.usage)
    )


def _read_transcription_response(response: httpx2.Response) -> VoiceTranscript | CallFailure:
    if response.status_code != 200:
        delay = retry_after_seconds(response.headers)
        return failure_for_status(response.status_code, f"status {response.status_code}", delay)
    try:
        envelope = _TranscriptionEnvelope.model_validate_json(response.content)
    except ValidationError:
        return CallFailure("provider_error", "unreadable response body", 200, "transient")
    if envelope.error is not None:
        return _embedded_failure(envelope.error)
    spoken = [
        SpokenWord(text=word.word.strip(), start=word.start, end=word.end)
        for word in envelope.words or []
        if word.type in (None, "word") and word.word.strip()
    ]
    if not spoken:
        # A transcript without word timings can't time anything; one try, the caller falls back.
        return CallFailure("empty", "no word timings in the answer", 200, "never")
    cost = envelope.usage.cost if envelope.usage is not None else None
    return VoiceTranscript(words=spoken, cost_usd=cost)


class OpenRouterMediaClient:
    """The voice, transcript and AI-picture calls. Pass an ``httpx2.Client`` in tests."""

    def __init__(
        self,
        api_key: str,
        *,
        http_client: httpx2.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._api_key = api_key
        self._http = http_client or httpx2.Client(timeout=PICTURE_TIMEOUT_SECONDS)
        self._sleep = sleep
        # max_retries=0: call_with_retry_rules owns every retry.
        self._openai = openai.OpenAI(
            base_url=BASE_URL,
            api_key=api_key,
            max_retries=0,
            timeout=SPEECH_TIMEOUT_SECONDS,
            http_client=http_client,
        )

    def speak(self, text: str, voice: VideoVoice) -> bytes:
        """The whole text voiced as MP3. Raises ``MediaCallError``."""
        outcome = call_with_retry_rules(lambda: self._speak_once(text, voice), sleep=self._sleep)
        if isinstance(outcome, CallFailure):
            raise self._error(outcome)
        add_cost("llm", len(text) * voice.price_per_character_usd)
        return outcome

    def _speak_once(self, text: str, voice: VideoVoice) -> bytes | CallFailure:
        try:
            raw = self._openai.audio.speech.with_raw_response.create(
                model=voice.model,
                voice=voice.voice,
                input=text,
                instructions=voice.instructions,
                response_format="mp3",
            )
        except openai.APIError as error:
            return failure_for_openai_error(error)
        content_type = raw.http_response.headers.get("content-type", "")
        if content_type.startswith("application/json"):
            return CallFailure("provider_error", "an error instead of audio", 200, "transient")
        if not raw.http_response.content:
            return CallFailure("empty", "no audio in the answer", 200, "transient")
        return raw.http_response.content

    def make_cutout(
        self, prompt: str, *, model: str, reference_png: bytes | None = None
    ) -> GeneratedPicture:
        """One transparent PNG cut-out (3:4) from Seedream, matching ``reference_png`` when
        given. Raises ``MediaCallError``."""
        outcome = call_with_retry_rules(
            lambda: self._make_cutout_once(prompt, model, reference_png), sleep=self._sleep
        )
        if isinstance(outcome, CallFailure):
            raise self._error(outcome)
        add_cost("llm", outcome.cost_usd)
        return outcome

    def _make_cutout_once(
        self, prompt: str, model: str, reference_png: bytes | None
    ) -> GeneratedPicture | CallFailure:
        body: dict[str, object] = {
            "model": model,
            "prompt": prompt,
            "aspect_ratio": CUTOUT_ASPECT_RATIO,
            "resolution": CUTOUT_RESOLUTION,
            "background": "transparent",
            "output_format": "png",
            "response_format": "b64_json",
        }
        if reference_png is not None:
            reference = "data:image/png;base64," + base64.b64encode(reference_png).decode()
            body["input_references"] = [{"type": "image_url", "image_url": {"url": reference}}]
        try:
            response = self._http.post(
                f"{BASE_URL}/images",
                json=body,
                headers={"Authorization": f"Bearer {self._api_key}"},
                timeout=PICTURE_TIMEOUT_SECONDS,
            )
        except httpx2.TimeoutException:
            return CallFailure("timeout", "request timed out", None, "transient")
        except httpx2.TransportError as error:
            return CallFailure(
                "http", f"transport error: {type(error).__name__}", None, "transient"
            )
        return _read_images_response(response, needs_see_through=True)

    def make_backdrop(self, prompt: str, *, model: str) -> GeneratedPicture:
        """One wide (21:9) opaque photo of a place from Seedream. Raises ``MediaCallError``."""
        return self._make_opaque_picture(prompt, model, BACKDROP_ASPECT_RATIO, extra_body={})

    def make_card_image(self, prompt: str, *, model: str) -> GeneratedPicture:
        """One 3:2 opaque photo-style PNG for an editorial-stack photo card from Seedream (the
        card is 920x640, about 1.44 wide; 3:2 is the nearest shape Seedream 5.5 makes). Raises
        ``MediaCallError``."""
        return self._make_opaque_picture(
            prompt, model, CARD_IMAGE_ASPECT_RATIO, extra_body={"background": "opaque"}
        )

    def _make_opaque_picture(
        self, prompt: str, model: str, aspect_ratio: str, *, extra_body: dict[str, object]
    ) -> GeneratedPicture:
        """One opaque picture; ``extra_body`` adds request fields (the backdrop sends none, as
        it always has)."""
        outcome = call_with_retry_rules(
            lambda: self._make_opaque_picture_once(prompt, model, aspect_ratio, extra_body),
            sleep=self._sleep,
        )
        if isinstance(outcome, CallFailure):
            raise self._error(outcome)
        add_cost("llm", outcome.cost_usd)
        return outcome

    def _make_opaque_picture_once(
        self, prompt: str, model: str, aspect_ratio: str, extra_body: dict[str, object]
    ) -> GeneratedPicture | CallFailure:
        body: dict[str, object] = {
            "model": model,
            "prompt": prompt,
            "aspect_ratio": aspect_ratio,
            "resolution": CUTOUT_RESOLUTION,
            "output_format": "png",
            "response_format": "b64_json",
            **extra_body,
        }
        try:
            response = self._http.post(
                f"{BASE_URL}/images",
                json=body,
                headers={"Authorization": f"Bearer {self._api_key}"},
                timeout=PICTURE_TIMEOUT_SECONDS,
            )
        except httpx2.TimeoutException:
            return CallFailure("timeout", "request timed out", None, "transient")
        except httpx2.TransportError as error:
            return CallFailure(
                "http", f"transport error: {type(error).__name__}", None, "transient"
            )
        return _read_images_response(response, needs_see_through=False)

    def start_card_clip(self, prompt: str, *, model: str, seconds: int) -> str:
        """Start one silent 720p 16:9 clip of ``seconds``; returns the job's id, to follow with
        ``card_clip_state``. Raises ``MediaCallError``."""
        outcome = call_with_retry_rules(
            lambda: self._start_card_clip_once(prompt, model, seconds), sleep=self._sleep
        )
        if isinstance(outcome, CallFailure):
            raise self._error(outcome)
        return outcome

    def _start_card_clip_once(self, prompt: str, model: str, seconds: int) -> str | CallFailure:
        body: dict[str, object] = {
            "model": model,
            "prompt": prompt,
            "duration": seconds,
            "resolution": CLIP_RESOLUTION,
            "aspect_ratio": CLIP_ASPECT_RATIO,
            "generate_audio": False,
        }
        response = self._send("POST", f"{BASE_URL}/videos", body=body)
        if isinstance(response, CallFailure):
            return response
        if response.status_code not in (200, 201, 202):
            return failure_for_status(
                response.status_code,
                f"status {response.status_code}",
                delay=retry_after_seconds(response.headers),
            )
        try:
            started = _ClipStarted.model_validate_json(response.content)
        except ValidationError:
            return CallFailure("provider_error", "unreadable answer", response.status_code, "never")
        if not started.id:
            return CallFailure("provider_error", "no job id", response.status_code, "never")
        return started.id

    def card_clip_state(self, job_id: str) -> ClipJobState:
        """Whether the clip job is still working, done or failed. Raises ``MediaCallError``
        when OpenRouter can't be asked."""
        outcome = call_with_retry_rules(lambda: self._clip_state_once(job_id), sleep=self._sleep)
        if isinstance(outcome, CallFailure):
            raise self._error(outcome)
        return outcome

    def _clip_state_once(self, job_id: str) -> ClipJobState | CallFailure:
        response = self._send("GET", f"{BASE_URL}/videos/{job_id}")
        if isinstance(response, CallFailure):
            return response
        if response.status_code != 200:
            return failure_for_status(
                response.status_code,
                f"status {response.status_code}",
                delay=retry_after_seconds(response.headers),
            )
        try:
            job = _ClipJob.model_validate_json(response.content)
        except ValidationError:
            return CallFailure("provider_error", "unreadable answer", 200, "transient")
        if job.status == "completed":
            return ClipJobState("done", cost_usd=_picture_cost(job.usage))
        if job.status in CLIP_FAILED_STATUSES:
            reason = job.failure_reason()[:DETAIL_LIMIT]
            return ClipJobState("failed", detail=f"{job.status}: {reason}")
        return ClipJobState("working")

    def download_card_clip(self, job_id: str) -> bytes:
        """The finished clip's MP4. Raises ``MediaCallError``."""
        outcome = call_with_retry_rules(lambda: self._download_once(job_id), sleep=self._sleep)
        if isinstance(outcome, CallFailure):
            raise self._error(outcome)
        return outcome

    def _download_once(self, job_id: str) -> bytes | CallFailure:
        response = self._send("GET", f"{BASE_URL}/videos/{job_id}/content?index=0")
        if isinstance(response, CallFailure):
            return response
        if response.status_code != 200:
            return failure_for_status(
                response.status_code,
                f"status {response.status_code}",
                delay=retry_after_seconds(response.headers),
            )
        if not response.content:
            return CallFailure("empty", "the clip was empty", 200, "transient")
        return response.content

    def _send(
        self, method: Literal["GET", "POST"], url: str, *, body: dict[str, object] | None = None
    ) -> httpx2.Response | CallFailure:
        """One request with the key; a timeout or a dropped connection is a transient failure.
        Redirects are not followed, so the key never goes to another host."""
        try:
            return self._http.request(
                method,
                url,
                json=body,
                headers={"Authorization": f"Bearer {self._api_key}"},
                timeout=CLIP_TIMEOUT_SECONDS,
                follow_redirects=False,
            )
        except httpx2.TimeoutException:
            return CallFailure("timeout", "request timed out", None, "transient")
        except httpx2.TransportError as error:
            return CallFailure(
                "http", f"transport error: {type(error).__name__}", None, "transient"
            )

    def transcribe_words(self, audio: bytes, *, audio_format: str, model: str) -> VoiceTranscript:
        """Every word heard in ``audio`` (English) with its start and end. Raises
        ``MediaCallError``."""
        outcome = call_with_retry_rules(
            lambda: self._transcribe_once(audio, audio_format, model), sleep=self._sleep
        )
        if isinstance(outcome, CallFailure):
            raise self._error(outcome)
        add_cost("llm", outcome.cost_usd)
        return outcome

    def _transcribe_once(
        self, audio: bytes, audio_format: str, model: str
    ) -> VoiceTranscript | CallFailure:
        body = {
            "model": model,
            "input_audio": {"data": base64.b64encode(audio).decode(), "format": audio_format},
            "language": "en",
            "response_format": "verbose_json",
            "timestamp_granularities": ["word"],
            "temperature": 0,
        }
        try:
            response = self._http.post(
                f"{BASE_URL}/audio/transcriptions",
                json=body,
                headers={"Authorization": f"Bearer {self._api_key}"},
                timeout=TRANSCRIPTION_TIMEOUT_SECONDS,
            )
        except httpx2.TimeoutException:
            return CallFailure("timeout", "request timed out", None, "transient")
        except httpx2.TransportError as error:
            return CallFailure(
                "http", f"transport error: {type(error).__name__}", None, "transient"
            )
        return _read_transcription_response(response)

    def _error(self, failure: CallFailure) -> MediaCallError:
        detail = failure.detail.replace(self._api_key, "[redacted]")[:DETAIL_LIMIT]
        return MediaCallError(failure.kind, detail, failure.status)
