"""OpenRouter calls the structured-chat client can't make: the voice and the AI pictures.

- **Voice:** one call to ``/audio/speech`` through the OpenAI SDK, MP3 asked for explicitly
  (the default is raw PCM). It returns no usage, so its cost is characters x the price per
  character.
- **AI picture:** a chat call with ``modalities: ["image", "text"]`` and a 9:16 ``image_config``
  (the hand-run experiment's shape). The picture comes back as a base64 data URL. Sent with
  httpx2 rather than the OpenAI SDK, so the Langfuse wrapper doesn't upload the picture as a
  generation; the step traces it with a hand-written span instead.

Both use the LLM client's retry rules (``call_with_retry_rules``), not a second policy, and add
their cost to the current meter. Errors never carry the API key or a response body.
"""

import base64
import binascii
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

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

logger = logging.getLogger(__name__)

SPEECH_TIMEOUT_SECONDS = 300.0
PICTURE_TIMEOUT_SECONDS = 180.0
DETAIL_LIMIT = 300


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


class OpenRouterMediaClient:
    """The voice and AI-picture calls. Pass an ``httpx2.Client`` in tests."""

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

    def make_picture(self, prompt: str, model: str) -> GeneratedPicture:
        """One AI picture, 9:16. Raises ``MediaCallError``."""
        outcome = call_with_retry_rules(
            lambda: self._make_picture_once(prompt, model), sleep=self._sleep
        )
        if isinstance(outcome, CallFailure):
            raise self._error(outcome)
        add_cost("llm", outcome.cost_usd)
        return outcome

    def _make_picture_once(self, prompt: str, model: str) -> GeneratedPicture | CallFailure:
        body = {
            "model": model,
            "modalities": ["image", "text"],
            "image_config": {"aspect_ratio": "9:16"},
            "messages": [{"role": "user", "content": prompt}],
        }
        try:
            response = self._http.post(
                f"{BASE_URL}/chat/completions",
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
        return _read_picture_response(response)

    def _error(self, failure: CallFailure) -> MediaCallError:
        detail = failure.detail.replace(self._api_key, "[redacted]")[:DETAIL_LIMIT]
        return MediaCallError(failure.kind, detail, failure.status)
