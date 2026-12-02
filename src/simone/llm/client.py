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
from collections.abc import Callable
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
    ChatCompletionMessageParam,
    ChatCompletionSystemMessageParam,
    ChatCompletionUserMessageParam,
)
from openai.types.shared_params import ResponseFormatJSONSchema
from openai.types.shared_params.response_format_json_schema import JSONSchema
from pydantic import BaseModel, ValidationError

from simone.config import Settings
from simone.costs import add_cost
from simone.db.briefs_repo import Pins, StepPin
from simone.llm.errors import ErrorKind, LLMCallError, StepName

__all__ = ["LLMCallError", "LLMClient", "StepName", "StructuredResult", "Usage"]

BASE_URL = "https://openrouter.ai/api/v1"
TIMEOUT_SECONDS = 120.0
MAX_ATTEMPTS = 3
BACKOFF_SECONDS = (1.0, 4.0)
MAX_RETRY_AFTER_SECONDS = 60.0
SCHEMA_RETRIES = 1
MAX_TOKENS: dict[StepName, int] = {
    "plan": 4000,
    "extract": 4000,
    "cross_check": 16000,
    "synthesize": 16000,
    "reflect": 16000,
    "judge_true": 8000,  # medium reasoning plus a short verdict, reason and source list
    "write_script": 16000,  # a whole script at medium reasoning, like synthesize's brief
    # The scriptwriter's judges: medium reasoning plus a short verdict, like judge_true.
    "judge_easy_to_understand": 8000,
    "judge_hook_grabs_attention": 8000,
    "judge_ending_pays_off_hook": 8000,
    "judge_script_grounding": 8000,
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
class _Failure:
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


def _status_failure(status: int, detail: str, delay: float | None = None) -> _Failure:
    if status in RETRYABLE_STATUSES:
        return _Failure("http", detail, status, "transient", delay)
    kinds: dict[int, ErrorKind] = {400: "bad_request", 401: "auth", 402: "credits", 403: "auth"}
    return _Failure(kinds.get(status, "http"), detail, status, "never")


def _retry_after(headers: httpx2.Headers) -> float | None:
    raw = headers.get("retry-after")
    if raw is None:
        return None
    try:
        seconds = float(raw)
    except ValueError:
        return None
    return min(max(seconds, 0.0), MAX_RETRY_AFTER_SECONDS)


def _embedded_error_failure(error: _ErrorBody) -> _Failure:
    detail = error.message or "error field in a 200 response"
    code = error.code
    if isinstance(code, str) and code.isdigit():
        code = int(code)
    if isinstance(code, int):
        failure = _status_failure(code, detail)
        if failure.kind != "http" or failure.retry == "transient":
            return failure
    return _Failure("provider_error", detail, 200, "transient")


def _inspect(envelope: _Envelope) -> _Success | _Failure:
    """Classify a 200 response: the content to validate, or why the call failed."""
    if envelope.error is not None:
        return _embedded_error_failure(envelope.error)
    choices = envelope.choices or []
    if not choices:
        return _Failure("empty", "response has no choices", 200, "transient")
    choice = choices[0]
    if choice.error is not None:
        return _embedded_error_failure(choice.error)
    message = choice.message or _Message()
    if choice.finish_reason == "error":
        return _Failure("provider_error", "finish_reason was error", 200, "transient")
    if choice.finish_reason == "length":
        return _Failure("truncated", "output hit max tokens", 200, "never")
    if choice.finish_reason == "content_filter":
        return _Failure("refusal", "blocked by content filter", 200, "never")
    if message.refusal:
        return _Failure("refusal", message.refusal, 200, "never")
    if not (message.content and message.content.strip()):
        return _Failure("empty", "message content was empty", 200, "transient")
    return _Success(message.content, _usage_from(envelope))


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
        self._langfuse = Langfuse(
            public_key=settings.langfuse_public_key,
            secret_key=settings.langfuse_secret_key,
            base_url=settings.langfuse_base_url,
            environment=settings.langfuse_tracing_environment,
            tracing_enabled=tracing_enabled,
        )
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
        self, step: StepName, *, system: str, user: str, schema: type[T]
    ) -> T:
        return self.structured_with_usage(step, system=system, user=user, schema=schema).value

    def structured_with_usage[T: BaseModel](
        self, step: StepName, *, system: str, user: str, schema: type[T]
    ) -> StructuredResult[T]:
        """Call the step's pinned model and return the validated object plus tokens and cost."""
        pin = self._pins.steps.get(step)
        if pin is None:
            raise LLMCallError(step, "bad_request", "no model pinned for this step")
        transient_failures = 0
        schema_failures = 0
        while True:
            outcome = self._attempt(step, pin, system, user, schema)
            if isinstance(outcome, _Success):
                add_cost("llm", outcome.usage.cost_usd)  # paid even if the reply fails its schema
                try:
                    value = schema.model_validate_json(outcome.content)
                except ValidationError as exc:
                    outcome = _Failure(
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
        self, step: StepName, pin: StepPin, system: str, user: str, schema: type[T]
    ) -> _Success | _Failure:
        model, provider = pin.model, pin.provider
        messages: list[ChatCompletionMessageParam] = [
            ChatCompletionSystemMessageParam(role="system", content=system),
            ChatCompletionUserMessageParam(role="user", content=user),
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
        except openai.APITimeoutError:
            return _Failure("timeout", "request timed out", None, "transient")
        except openai.APIConnectionError as exc:
            return _Failure("http", f"connection error: {exc}", None, "transient")
        except openai.APIStatusError as exc:
            return _status_failure(exc.status_code, exc.message, _retry_after(exc.response.headers))
        try:
            envelope = _Envelope.model_validate_json(raw.http_response.content)
        except ValidationError:
            return _Failure("provider_error", "unreadable response body", 200, "transient")
        return _inspect(envelope)

    def _scrub(self, text: str) -> str:
        return text.replace(self._api_key, "[redacted]")[:DETAIL_LIMIT]
