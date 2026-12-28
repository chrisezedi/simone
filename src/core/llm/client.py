"""LLMClient: every OpenRouter chat call goes through here (spec "Call wrappers and retries").

Chat Completions with a strict ``json_schema`` response format, the step's pinned model and
provider, ``max_retries=0`` on the SDK (this wrapper owns retries), and failure detection on
HTTP 200 responses. Calls go through ``langfuse.openai`` so each becomes a Langfuse generation
named after its step.

Retry table (transient failures share one budget of 3 attempts, backoff 1 s then 4 s):
    408, 429 (Retry-After honoured), 500, 502, 503, 504, timeouts/connection errors,
    200 with an ``error`` field or ``finish_reason`` "error", empty content   -> retried
    400, 401, 402, 403, truncated ("length"), refusals/"content_filter"       -> never retried
    schema violation (Pydantic)                                              -> one extra attempt
"""

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

import httpx2
import openai
from langfuse import Langfuse

# langfuse.openai has no client class of its own: importing it patches openai's Completions in
# place and re-exports openai.OpenAI (hence attr-defined). This is the only file allowed to
# import it (approved typing exception).
from langfuse.openai import OpenAI  # type: ignore[attr-defined]
from openai.types.chat import (
    ChatCompletionContentPartImageParam,
    ChatCompletionContentPartParam,
    ChatCompletionContentPartTextParam,
    ChatCompletionMessageParam,
    ChatCompletionSystemMessageParam,
    ChatCompletionUserMessageParam,
)
from openai.types.chat.chat_completion_content_part_image_param import ImageURL
from openai.types.shared_params import ResponseFormatJSONSchema
from openai.types.shared_params.response_format_json_schema import JSONSchema
from pydantic import BaseModel, ValidationError

from core.config import Settings
from core.costs import add_cost
from core.db.briefs_repo import Pins, StepPin
from core.llm.errors import ErrorKind, LLMCallError, StepName

__all__ = [
    "CallFailure",
    "LLMCallError",
    "LLMClient",
    "StepName",
    "StructuredResult",
    "Usage",
    "call_with_retry_rules",
    "failure_for_openai_error",
    "failure_for_status",
    "retry_after_seconds",
]

BASE_URL = "https://openrouter.ai/api/v1"
# Stand-ins for running without Langfuse (see ``_connect_langfuse``). Port 9 on this computer:
# nothing normally listens there.
NO_LANGFUSE_KEY = "no-langfuse"
NO_LANGFUSE_ADDRESS = "http://127.0.0.1:9"
TIMEOUT_SECONDS = 120.0
MAX_ATTEMPTS = 3
BACKOFF_SECONDS = (1.0, 4.0)
MAX_RETRY_AFTER_SECONDS = 60.0
SCHEMA_RETRIES = 1
MAX_TOKENS: dict[StepName, int] = {
    "plan": 4000,
    "choose_angle": 4000,
    "target_queries": 4000,
    "enriching_queries": 4000,
    # Three candidate answers and a short reason at medium reasoning, like synthesize's brief.
    "choose_main_answer": 16000,
    "extract": 4000,
    "cross_check": 16000,
    "synthesize": 16000,
    "reflect": 16000,
    "judge_true": 8000,  # medium reasoning plus a short verdict, reason and source list
    "write_script": 16000,  # a whole script at medium reasoning, like synthesize's brief
    "write_post": 16000,  # a title and a short description at medium reasoning
    # The scriptwriter's judges: medium reasoning plus a short verdict, like judge_true.
    "judge_easy_to_understand": 8000,
    "judge_hook_grabs_attention": 8000,
    "judge_ending_pays_off_hook": 8000,
    "judge_script_grounding": 8000,
    # Editorial stack videos: the card plan (a few thousand tokens of JSON at medium
    # reasoning) and one photo pick (a short answer at low reasoning).
    "video_plan_cards": 24000,
    "video_pick_photo": 6000,
    # The photos worth a closer look: up to ten numbers, at low reasoning.
    "video_shortlist_photos": 4000,
    # An arrow's tip and its check: one short answer each, at low reasoning.
    "video_place_arrow": 4000,
    "video_check_arrow": 4000,
    # The check of a card's AI image: one yes or no with a sentence, at low reasoning.
    "video_check_ai_image": 4000,
    # The check of a card's AI clip from three frames: one yes or no with a sentence.
    "video_check_ai_clip": 4000,
    # A card's animated diagram: about 7,000 tokens of SVG and motion at medium reasoning.
    "video_draw_diagram": 20000,
    # The pick of a card's real Pexels clip: a number and a sentence.
    "video_pick_real_clip": 4000,
}
RETRYABLE_STATUSES = frozenset({408, 429, 500, 502, 503, 504})
DETAIL_LIMIT = 500


class _Lenient(BaseModel):
    """Base for models of external data: ignore unknown fields."""

    model_config = {"extra": "ignore"}


class _ErrorBody(_Lenient):
    code: int | str | None = None
    message: str | None = None


class _Message(_Lenient):
    content: str | None = None
    refusal: str | None = None


class _Choice(_Lenient):
    finish_reason: str | None = None
    message: _Message | None = None
    error: _ErrorBody | None = None


class _CostDetails(_Lenient):
    upstream_inference_cost: float | None = None


class _Usage(_Lenient):
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    cost: float | None = None
    is_byok: bool | None = None
    cost_details: _CostDetails | None = None


class _Envelope(_Lenient):
    model: str | None = None
    choices: list[_Choice] | None = None
    error: _ErrorBody | None = None
    usage: _Usage | None = None


@dataclass(frozen=True)
class Usage:
    """Tokens and cost of one successful call. Every field is nullable (external data)."""

    model: str | None
    prompt_tokens: int | None
    completion_tokens: int | None
    total_tokens: int | None
    is_byok: bool | None
    reported_cost: float | None  # usage.cost (0 under BYOK, build note L8)
    upstream_cost: float | None  # usage.cost_details.upstream_inference_cost
    cost_usd: float | None  # real spend: upstream cost when BYOK, else usage.cost


@dataclass(frozen=True)
class StructuredResult[T: BaseModel]:
    value: T
    usage: Usage


@dataclass(frozen=True)
class CallFailure:
    """Why one attempt at a call failed, and whether the retry table retries it."""

    kind: ErrorKind
    detail: str
    status: int | None
    retry: Literal["transient", "schema", "never"]
    delay: float | None = None


@dataclass(frozen=True)
class _Success:
    content: str
    usage: Usage


def _usage_from(envelope: _Envelope) -> Usage:
    raw = envelope.usage or _Usage()
    upstream = raw.cost_details.upstream_inference_cost if raw.cost_details else None
    cost_usd = upstream if raw.is_byok is True else raw.cost
    return Usage(
        model=envelope.model,
        prompt_tokens=raw.prompt_tokens,
        completion_tokens=raw.completion_tokens,
        total_tokens=raw.total_tokens,
        is_byok=raw.is_byok,
        reported_cost=raw.cost,
        upstream_cost=upstream,
        cost_usd=cost_usd,
    )


def failure_for_status(status: int, detail: str, delay: float | None = None) -> CallFailure:
    if status in RETRYABLE_STATUSES:
        return CallFailure("http", detail, status, "transient", delay)
    kinds: dict[int, ErrorKind] = {400: "bad_request", 401: "auth", 402: "credits", 403: "auth"}
    return CallFailure(kinds.get(status, "http"), detail, status, "never")


def retry_after_seconds(headers: httpx2.Headers) -> float | None:
    raw = headers.get("retry-after")
    if raw is None:
        return None
    try:
        seconds = float(raw)
    except ValueError:
        return None
    return min(max(seconds, 0.0), MAX_RETRY_AFTER_SECONDS)


def _embedded_error_failure(error: _ErrorBody) -> CallFailure:
    detail = error.message or "error field in a 200 response"
    code = error.code
    if isinstance(code, str) and code.isdigit():
        code = int(code)
    if isinstance(code, int):
        failure = failure_for_status(code, detail)
        if failure.kind != "http" or failure.retry == "transient":
            return failure
    return CallFailure("provider_error", detail, 200, "transient")


def failure_for_openai_error(error: openai.APIError) -> CallFailure:
    """Classify an error the OpenAI SDK raised, by the retry table above."""
    if isinstance(error, openai.APITimeoutError):
        return CallFailure("timeout", "request timed out", None, "transient")
    if isinstance(error, openai.APIConnectionError):
        return CallFailure("http", f"connection error: {error}", None, "transient")
    if isinstance(error, openai.APIStatusError):
        delay = retry_after_seconds(error.response.headers)
        return failure_for_status(error.status_code, error.message, delay)
    return CallFailure(
        "provider_error", f"unexpected API error: {type(error).__name__}", None, "never"
    )


def call_with_retry_rules[T](
    attempt: Callable[[], T | CallFailure], *, sleep: Callable[[float], None]
) -> T | CallFailure:
    """Run ``attempt`` under the retry table: a transient failure is tried again, up to
    ``MAX_ATTEMPTS`` in all, after the backoff (or the server's Retry-After); any other failure
    is returned at once, as is the last transient one. For calls that aren't structured chat
    (speech, pictures), so every OpenRouter call shares one set of retry rules."""
    transient_failures = 0
    while True:
        outcome = attempt()
        if not isinstance(outcome, CallFailure) or outcome.retry != "transient":
            return outcome
        transient_failures += 1
        if transient_failures >= MAX_ATTEMPTS:
            return outcome
        delay = outcome.delay
        sleep(BACKOFF_SECONDS[transient_failures - 1] if delay is None else delay)


def _inspect(envelope: _Envelope) -> _Success | CallFailure:
    """Classify a 200 response: the content to validate, or why the call failed."""
    if envelope.error is not None:
        return _embedded_error_failure(envelope.error)
    choices = envelope.choices or []
    if not choices:
        return CallFailure("empty", "response has no choices", 200, "transient")
    choice = choices[0]
    if choice.error is not None:
        return _embedded_error_failure(choice.error)
    message = choice.message or _Message()
    if choice.finish_reason == "error":
        return CallFailure("provider_error", "finish_reason was error", 200, "transient")
    if choice.finish_reason == "length":
        return CallFailure("truncated", "output hit max tokens", 200, "never")
    if choice.finish_reason == "content_filter":
        return CallFailure("refusal", "blocked by content filter", 200, "never")
    if message.refusal:
        return CallFailure("refusal", message.refusal, 200, "never")
    if not (message.content and message.content.strip()):
        return CallFailure("empty", "message content was empty", 200, "transient")
    return _Success(message.content, _usage_from(envelope))


def _user_message(text: str, images: Sequence[str]) -> ChatCompletionUserMessageParam:
    """The user's turn: plain text, or the text followed by its images."""
    if not images:
        return ChatCompletionUserMessageParam(role="user", content=text)
    parts: list[ChatCompletionContentPartParam] = [
        ChatCompletionContentPartTextParam(type="text", text=text)
    ]
    parts.extend(
        ChatCompletionContentPartImageParam(type="image_url", image_url=ImageURL(url=image))
        for image in images
    )
    return ChatCompletionUserMessageParam(role="user", content=parts)


def _connect_langfuse(settings: Settings, *, tracing_enabled: bool) -> Langfuse:
    """The Langfuse client for these settings; without keys, one that sends nothing."""
    keys = settings.find_langfuse_keys()
    if keys is None:
        # The SDK has no "off" without a client: given no keys it registers none, and its OpenAI
        # wrapper then warns about the missing key on every model call. So register a switched-off
        # client under stand-in keys. The address leads nowhere, in case anything ever tried it.
        return Langfuse(
            public_key=NO_LANGFUSE_KEY,
            secret_key=NO_LANGFUSE_KEY,
            base_url=NO_LANGFUSE_ADDRESS,
            tracing_enabled=False,
        )
    return Langfuse(
        public_key=keys.public_key,
        secret_key=keys.secret_key,
        base_url=keys.base_url,
        environment=settings.langfuse_tracing_environment,
        tracing_enabled=tracing_enabled,
    )


class LLMClient:
    """Structured-output calls for the pipeline steps, with the spec's retry behaviour."""

    def __init__(
        self,
        settings: Settings,
        pins: Pins,
        *,
        http_client: httpx2.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        tracing_enabled: bool = True,
    ) -> None:
        self._pins = pins
        self._api_key = settings.openrouter_api_key
        self._sleep = sleep
        # Langfuse must be initialised before the OpenAI client is created (setup order); the
        # wrapper finds it through the SDK's registry of clients.
        self._langfuse = _connect_langfuse(settings, tracing_enabled=tracing_enabled)
        # api_key is explicit so the SDK never falls back to OPENAI_API_KEY; max_retries=0
        # because this class owns every retry.
        self._openai: openai.OpenAI = OpenAI(
            base_url=BASE_URL,
            api_key=self._api_key,
            max_retries=0,
            timeout=TIMEOUT_SECONDS,
            http_client=http_client,
        )

    @property
    def langfuse(self) -> Langfuse:
        """The Langfuse client the OpenAI wrapper reports to; the tracer must reuse it."""
        return self._langfuse

    def flush(self) -> None:
        """Send queued Langfuse data (call before the process exits)."""
        self._langfuse.flush()

    def structured[T: BaseModel](
        self,
        step: StepName,
        *,
        system: str,
        user: str,
        schema: type[T],
        images: Sequence[str] = (),
    ) -> T:
        return self.structured_with_usage(
            step, system=system, user=user, schema=schema, images=images
        ).value

    def structured_with_usage[T: BaseModel](
        self,
        step: StepName,
        *,
        system: str,
        user: str,
        schema: type[T],
        images: Sequence[str] = (),
    ) -> StructuredResult[T]:
        """Call the step's pinned model and return the validated object plus tokens and cost.

        ``images`` are image URLs (``data:`` URLs work), sent after the user text in order."""
        pin = self._pins.steps.get(step)
        if pin is None:
            raise LLMCallError(step, "bad_request", "no model pinned for this step")
        transient_failures = 0
        schema_failures = 0
        while True:
            outcome = self._attempt(step, pin, system, user, schema, images)
            if isinstance(outcome, _Success):
                add_cost("llm", outcome.usage.cost_usd)  # paid even if the reply fails its schema
                try:
                    value = schema.model_validate_json(outcome.content)
                except ValidationError as exc:
                    outcome = CallFailure(
                        "schema", f"{exc.error_count()} validation errors", 200, "schema"
                    )
                else:
                    return StructuredResult(value, outcome.usage)
            failure = outcome
            if failure.retry == "transient":
                transient_failures += 1
                if transient_failures < MAX_ATTEMPTS:
                    delay = failure.delay
                    self._sleep(BACKOFF_SECONDS[transient_failures - 1] if delay is None else delay)
                    continue
            elif failure.retry == "schema":
                schema_failures += 1
                if schema_failures <= SCHEMA_RETRIES:
                    continue
            raise LLMCallError(step, failure.kind, self._scrub(failure.detail), failure.status)

    def _attempt[T: BaseModel](
        self,
        step: StepName,
        pin: StepPin,
        system: str,
        user: str,
        schema: type[T],
        images: Sequence[str],
    ) -> _Success | CallFailure:
        model, provider = pin.model, pin.provider
        messages: list[ChatCompletionMessageParam] = [
            ChatCompletionSystemMessageParam(role="system", content=system),
            _user_message(user, images),
        ]
        response_format = ResponseFormatJSONSchema(
            type="json_schema",
            json_schema=JSONSchema(
                name=schema.__name__,
                strict=True,
                schema=openai.pydantic_function_tool(schema)["function"].get("parameters", {}),
            ),
        )
        try:
            # `name` is consumed by the langfuse wrapper (not part of the openai stub signature).
            raw = self._openai.chat.completions.with_raw_response.create(  # type: ignore[call-overload]
                name=step,
                model=model,
                messages=messages,
                response_format=response_format,
                reasoning_effort=pin.reasoning_effort,
                max_completion_tokens=MAX_TOKENS[step],
                extra_body={
                    "provider": {
                        "order": [provider],
                        "allow_fallbacks": False,
                        "require_parameters": True,
                    }
                },
                timeout=TIMEOUT_SECONDS,
            )
        except openai.APIError as error:
            return failure_for_openai_error(error)
        try:
            envelope = _Envelope.model_validate_json(raw.http_response.content)
        except ValidationError:
            return CallFailure("provider_error", "unreadable response body", 200, "transient")
        return _inspect(envelope)

    def _scrub(self, text: str) -> str:
        return text.replace(self._api_key, "[redacted]")[:DETAIL_LIMIT]
