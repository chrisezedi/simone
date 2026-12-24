"""LLMClient unit tests. No network: the real openai SDK runs over an httpx2 MockTransport and
Langfuse tracing is disabled."""

import json
from dataclasses import dataclass, field, replace

import httpx2
import pytest
from langfuse import Langfuse
from pydantic import BaseModel, Field

from core.config import PINS, PUBLISHER_PINS, SCRIPTWRITER_PINS, Settings
from core.costs import metered
from core.llm.client import CallFailure, LLMClient, StepName, call_with_retry_rules
from core.llm.errors import LLMCallError

API_KEY = "sk-or-test-SECRET-123"


class Probe(BaseModel):
    label: str
    items: list[str] = Field(min_length=2, max_length=3)


GOOD = json.dumps({"label": "fruit", "items": ["apple", "pear"]})
TOO_SHORT = json.dumps({"label": "fruit", "items": ["apple"]})

Reply = httpx2.Response | Exception


def completion(
    content: str | None = GOOD,
    *,
    finish_reason: str | None = "stop",
    refusal: str | None = None,
    choice_error: dict[str, object] | None = None,
    usage: dict[str, object] | None = None,
) -> dict[str, object]:
    message: dict[str, object] = {"role": "assistant", "content": content, "refusal": refusal}
    choice: dict[str, object] = {"index": 0, "finish_reason": finish_reason, "message": message}
    if choice_error is not None:
        choice["error"] = choice_error
    body: dict[str, object] = {
        "id": "gen-1",
        "object": "chat.completion",
        "created": 1,
        "model": "openai/gpt-6-luna",
        "choices": [choice],
    }
    if usage is not None:
        body["usage"] = usage
    return body


def ok(body: dict[str, object]) -> httpx2.Response:
    return httpx2.Response(200, json=body)


def status(code: int, headers: dict[str, str] | None = None) -> httpx2.Response:
    return httpx2.Response(
        code, json={"error": {"code": code, "message": f"boom {code}"}}, headers=headers
    )


@dataclass
class Harness:
    replies: list[Reply]
    requests: list[httpx2.Request] = field(default_factory=list)
    sleeps: list[float] = field(default_factory=list)

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def body(self, index: int = 0) -> dict[str, object]:
        loaded: object = json.loads(self.requests[index].content)
        assert isinstance(loaded, dict)
        return loaded


def settings() -> Settings:
    return Settings(
        openrouter_api_key=API_KEY,
        exa_api_key="exa",
        langfuse_public_key="pk-lf-test",
        langfuse_secret_key="sk-lf-test",
        langfuse_base_url="http://localhost:9",
        database_url="postgresql://x",
        test_database_url=None,
        max_concurrent_runs=2,
        port=8000,
    )


def build(*replies: Reply) -> tuple[LLMClient, Harness]:
    harness = Harness(replies=list(replies))
    http = httpx2.Client(transport=httpx2.MockTransport(harness.handler))
    client = LLMClient(
        settings(), PINS, http_client=http, sleep=harness.sleeps.append, tracing_enabled=False
    )
    return client, harness


def run(client: LLMClient, step: StepName = "plan") -> Probe:
    return client.structured(step, system="sys", user="usr", schema=Probe)


def fails(client: LLMClient, step: StepName = "plan") -> LLMCallError:
    with pytest.raises(LLMCallError) as caught:
        run(client, step)
    return caught.value


# --- success and request shape -------------------------------------------------------------


def test_success_returns_validated_object() -> None:
    client, harness = build(ok(completion()))
    result = run(client)
    assert result == Probe(label="fruit", items=["apple", "pear"])
    assert len(harness.requests) == 1


@pytest.mark.parametrize(
    ("step", "max_tokens"), [("plan", 4000), ("extract", 4000), ("synthesize", 16000)]
)
def test_request_carries_pins_schema_limits_and_timeout(step: StepName, max_tokens: int) -> None:
    client, harness = build(ok(completion()))
    run(client, step)
    request = harness.requests[0]
    body = harness.body()
    pin = PINS.steps[step]
    assert str(request.url) == "https://openrouter.ai/api/v1/chat/completions"
    assert body["model"] == pin.model
    assert body["provider"] == {
        "order": [pin.provider],
        "allow_fallbacks": False,
        "require_parameters": True,
    }
    assert body["max_completion_tokens"] == max_tokens
    response_format = body["response_format"]
    assert isinstance(response_format, dict)
    assert response_format["type"] == "json_schema"
    json_schema = response_format["json_schema"]
    assert isinstance(json_schema, dict)
    assert json_schema["strict"] is True
    schema_text = json.dumps(json_schema["schema"])
    assert "minItems" in schema_text and "maxItems" in schema_text
    assert body["messages"] == [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "usr"},
    ]
    timeout = request.extensions["timeout"]
    assert timeout["read"] == 120.0


def test_a_scriptwriter_client_sends_the_write_script_pin_and_a_16000_token_limit() -> None:
    harness = Harness(replies=[ok(completion())])
    fake_http_client = httpx2.Client(transport=httpx2.MockTransport(harness.handler))
    scriptwriter_client = LLMClient(
        settings(),
        SCRIPTWRITER_PINS,
        http_client=fake_http_client,
        sleep=harness.sleeps.append,
        tracing_enabled=False,
    )
    run(scriptwriter_client, "write_script")
    request_body = harness.body()
    assert request_body["model"] == "anthropic/claude-opus-5.5"
    assert request_body["provider"] == {
        "order": ["anthropic"],
        "allow_fallbacks": False,
        "require_parameters": True,
    }
    assert request_body["reasoning_effort"] == "medium"
    assert request_body["max_completion_tokens"] == 16000


def test_a_publisher_client_sends_the_write_post_pin_and_a_16000_token_limit() -> None:
    harness = Harness(replies=[ok(completion())])
    fake_http_client = httpx2.Client(transport=httpx2.MockTransport(harness.handler))
    publisher_client = LLMClient(
        settings(),
        PUBLISHER_PINS,
        http_client=fake_http_client,
        sleep=harness.sleeps.append,
        tracing_enabled=False,
    )
    run(publisher_client, "write_post")
    request_body = harness.body()
    assert request_body["model"] == "anthropic/claude-opus-5.5"
    assert request_body["reasoning_effort"] == "medium"
    assert request_body["max_completion_tokens"] == 16000


@pytest.mark.parametrize(
    ("step", "effort"), [("plan", "low"), ("extract", "low"), ("synthesize", "medium")]
)
def test_request_carries_the_steps_pinned_reasoning_effort(step: StepName, effort: str) -> None:
    client, harness = build(ok(completion()))
    run(client, step)
    assert PINS.steps[step].reasoning_effort == effort
    assert harness.body()["reasoning_effort"] == effort


def test_api_key_is_explicit_and_env_key_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-from-environment")
    client, harness = build(ok(completion()))
    run(client)
    assert harness.requests[0].headers["authorization"] == f"Bearer {API_KEY}"


def test_sdk_does_not_retry_on_its_own() -> None:
    # max_retries=0 on the SDK: every HTTP attempt is one the wrapper made (3 attempts, 2 sleeps).
    client, harness = build(status(500), status(500), status(500))
    fails(client)
    assert len(harness.requests) == 3


# --- failures on HTTP 200 ------------------------------------------------------------------


def test_top_level_error_field_is_retried() -> None:
    body: dict[str, object] = {"error": {"code": 502, "message": "upstream down"}}
    client, harness = build(ok(body), ok(body), ok(body))
    err = fails(client)
    assert (err.step, err.kind, err.status) == ("plan", "http", 502)
    assert len(harness.requests) == 3
    assert harness.sleeps == [1.0, 4.0]


def test_top_level_error_field_without_retryable_code_is_provider_error() -> None:
    body: dict[str, object] = {"error": {"message": "weird"}}
    client, harness = build(ok(body), ok(completion()))
    assert run(client) == Probe(label="fruit", items=["apple", "pear"])
    assert harness.sleeps == [1.0]


def test_choice_level_error_is_retried() -> None:
    bad = completion(None, finish_reason="stop", choice_error={"code": 500, "message": "x"})
    client, harness = build(ok(bad), ok(completion()))
    run(client)
    assert len(harness.requests) == 2


def test_finish_reason_error_is_retried_then_provider_error() -> None:
    bad = completion(None, finish_reason="error")
    client, harness = build(ok(bad), ok(bad), ok(bad))
    err = fails(client)
    assert err.kind == "provider_error"
    assert len(harness.requests) == 3
    assert harness.sleeps == [1.0, 4.0]


def test_finish_reason_length_is_truncated_and_not_retried() -> None:
    client, harness = build(ok(completion('{"label": "fr', finish_reason="length")))
    err = fails(client)
    assert err.kind == "truncated"
    assert len(harness.requests) == 1
    assert harness.sleeps == []


def test_finish_reason_content_filter_is_refusal_and_not_retried() -> None:
    client, harness = build(ok(completion(None, finish_reason="content_filter")))
    assert fails(client).kind == "refusal"
    assert len(harness.requests) == 1


def test_message_refusal_is_refusal_and_not_retried() -> None:
    client, harness = build(ok(completion(None, refusal="I can't help with that")))
    err = fails(client)
    assert err.kind == "refusal"
    assert len(harness.requests) == 1


def test_empty_content_is_retried_then_empty() -> None:
    client, harness = build(ok(completion("")), ok(completion(None)), ok(completion("  ")))
    err = fails(client)
    assert err.kind == "empty"
    assert len(harness.requests) == 3


def test_no_choices_counts_as_empty() -> None:
    body: dict[str, object] = {"id": "x", "model": "m", "choices": []}
    client, _ = build(ok(body), ok(body), ok(body))
    assert fails(client).kind == "empty"


# --- HTTP statuses -------------------------------------------------------------------------


@pytest.mark.parametrize("code", [408, 429, 500, 502, 503, 504])
def test_retryable_statuses_use_three_attempts_and_backoff(code: int) -> None:
    client, harness = build(status(code), status(code), status(code))
    err = fails(client)
    assert (err.kind, err.status) == ("http", code)
    assert len(harness.requests) == 3
    assert harness.sleeps == [1.0, 4.0]


def test_retry_then_success() -> None:
    client, harness = build(status(503), ok(completion()))
    assert run(client).label == "fruit"
    assert harness.sleeps == [1.0]


def test_timeouts_are_retried_then_timeout_error() -> None:
    timeout = httpx2.ReadTimeout("slow")
    client, harness = build(timeout, timeout, timeout)
    err = fails(client)
    assert (err.kind, err.status) == ("timeout", None)
    assert len(harness.requests) == 3
    assert harness.sleeps == [1.0, 4.0]


def test_429_retry_after_seconds_replaces_default_delay() -> None:
    client, harness = build(status(429, {"Retry-After": "7"}), ok(completion()))
    run(client)
    assert harness.sleeps == [7.0]


def test_429_without_retry_after_uses_default_delay() -> None:
    client, harness = build(status(429), status(429), ok(completion()))
    run(client)
    assert harness.sleeps == [1.0, 4.0]


@pytest.mark.parametrize(
    ("code", "kind"),
    [(400, "bad_request"), (401, "auth"), (402, "credits"), (403, "auth")],
)
def test_client_errors_are_not_retried(code: int, kind: str) -> None:
    client, harness = build(status(code))
    err = fails(client)
    assert (err.kind, err.status) == (kind, code)
    assert len(harness.requests) == 1
    assert harness.sleeps == []


def test_top_level_error_402_in_200_is_credits_and_not_retried() -> None:
    client, harness = build(ok({"error": {"code": 402, "message": "no credits"}}))
    assert fails(client).kind == "credits"
    assert len(harness.requests) == 1


# --- schema violations ---------------------------------------------------------------------


def test_schema_violation_gets_exactly_one_extra_attempt() -> None:
    client, harness = build(ok(completion(TOO_SHORT)), ok(completion(TOO_SHORT)))
    err = fails(client)
    assert err.kind == "schema"
    assert len(harness.requests) == 2
    assert harness.sleeps == []


def test_schema_violation_then_valid_succeeds() -> None:
    client, harness = build(ok(completion(TOO_SHORT)), ok(completion()))
    assert run(client).items == ["apple", "pear"]
    assert len(harness.requests) == 2


def test_invalid_json_is_a_schema_violation() -> None:
    client, harness = build(ok(completion("not json")), ok(completion("{")))
    assert fails(client).kind == "schema"
    assert len(harness.requests) == 2


# --- cost ----------------------------------------------------------------------------------


def test_every_paid_reply_is_added_to_the_run_meter_even_a_schema_retry() -> None:
    usage: dict[str, object] = {"cost": 0.001, "is_byok": False}
    client, _ = build(ok(completion("not json", usage=usage)), ok(completion(usage=usage)))
    with metered() as meter:
        client.structured("plan", system="s", user="u", schema=Probe)
    assert meter.summary()["llm"] == pytest.approx(0.002)


def test_cost_non_byok_uses_usage_cost() -> None:
    usage: dict[str, object] = {
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "total_tokens": 15,
        "cost": 0.0042,
        "is_byok": False,
        "cost_details": {"upstream_inference_cost": 0.0},
    }
    client, _ = build(ok(completion(usage=usage)))
    result = client.structured_with_usage("plan", system="s", user="u", schema=Probe)
    assert result.value.label == "fruit"
    assert result.usage.cost_usd == 0.0042
    assert result.usage.total_tokens == 15
    assert result.usage.model == "openai/gpt-6-luna"


def test_cost_byok_uses_upstream_inference_cost() -> None:
    usage: dict[str, object] = {
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "total_tokens": 15,
        "cost": 0,
        "is_byok": True,
        "cost_details": {"upstream_inference_cost": 0.0031},
    }
    client, _ = build(ok(completion(usage=usage)))
    result = client.structured_with_usage("plan", system="s", user="u", schema=Probe)
    assert result.usage.cost_usd == 0.0031
    assert result.usage.reported_cost == 0.0
    assert result.usage.is_byok is True


def test_cost_missing_fields_are_none() -> None:
    client, _ = build(ok(completion()))
    result = client.structured_with_usage("plan", system="s", user="u", schema=Probe)
    assert result.usage.cost_usd is None
    assert result.usage.total_tokens is None


def test_cost_byok_without_upstream_cost_is_none() -> None:
    usage: dict[str, object] = {"cost": 0, "is_byok": True}
    client, _ = build(ok(completion(usage=usage)))
    result = client.structured_with_usage("plan", system="s", user="u", schema=Probe)
    assert result.usage.cost_usd is None


# --- secrets -------------------------------------------------------------------------------


def test_error_never_contains_the_api_key() -> None:
    leaky = httpx2.Response(
        401, json={"error": {"code": 401, "message": f"bad key {API_KEY} rejected"}}
    )
    client, _ = build(leaky)
    err = fails(client)
    assert API_KEY not in str(err)
    assert API_KEY not in err.detail
    assert API_KEY not in repr(err)


def test_error_detail_format() -> None:
    client, _ = build(status(402))
    err = fails(client, "extract")
    assert err.error_detail() == "openrouter:extract: credits (402)"
    assert str(err) == "openrouter:extract: credits (402)"


def test_error_detail_without_status() -> None:
    err = LLMCallError("plan", "timeout", "slow")
    assert err.error_detail() == "openrouter:plan: timeout (no status)"


def test_exposes_the_langfuse_client_it_configured() -> None:
    client, _ = build()
    assert isinstance(client.langfuse, Langfuse)


def test_passes_the_tracing_environment_to_langfuse(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str | None] = []

    class RecordingLangfuse(Langfuse):
        def __init__(self, *, environment: str | None = None, **kwargs: str | bool | None) -> None:
            seen.append(environment)
            super().__init__(environment=environment, tracing_enabled=False)

    monkeypatch.setattr("core.llm.client.Langfuse", RecordingLangfuse)
    custom = replace(settings(), langfuse_tracing_environment="development")
    LLMClient(custom, PINS, tracing_enabled=False)
    assert seen == ["development"]


def test_every_step_has_an_output_token_limit() -> None:
    """A step without one fails at call time with a KeyError (found with the M3 judge)."""
    from typing import get_args

    from core.llm.client import MAX_TOKENS

    assert set(get_args(StepName)) == set(MAX_TOKENS)


# --- pictures in the user turn, and the shared retry rules ---------------------------------


def test_images_follow_the_user_text_as_image_parts() -> None:
    client, harness = build(ok(completion()))
    client.structured(
        "plan", system="sys", user="usr", schema=Probe, images=["data:image/jpeg;base64,AAA"]
    )
    assert harness.body()["messages"] == [
        {"role": "system", "content": "sys"},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "usr"},
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AAA"}},
            ],
        },
    ]


def test_call_with_retry_rules_retries_transient_failures_with_backoff() -> None:
    outcomes: list[str | CallFailure] = [
        CallFailure("http", "boom", 503, "transient"),
        CallFailure("timeout", "slow", None, "transient"),
        "done",
    ]
    sleeps: list[float] = []
    assert call_with_retry_rules(lambda: outcomes.pop(0), sleep=sleeps.append) == "done"
    assert sleeps == [1.0, 4.0]


def test_call_with_retry_rules_gives_up_after_three_attempts() -> None:
    attempts: list[int] = []

    def always_busy() -> str | CallFailure:
        attempts.append(1)
        return CallFailure("http", "busy", 503, "transient")

    outcome = call_with_retry_rules(always_busy, sleep=lambda _: None)
    assert isinstance(outcome, CallFailure)
    assert len(attempts) == 3


def test_call_with_retry_rules_never_retries_a_refusal() -> None:
    attempts: list[int] = []

    def refused() -> str | CallFailure:
        attempts.append(1)
        return CallFailure("bad_request", "no", 400, "never")

    outcome = call_with_retry_rules(refused, sleep=lambda _: None)
    assert isinstance(outcome, CallFailure)
    assert outcome.kind == "bad_request"
    assert len(attempts) == 1


def test_call_with_retry_rules_honours_retry_after() -> None:
    outcomes: list[str | CallFailure] = [
        CallFailure("http", "slow down", 429, "transient", 7.0),
        "ok",
    ]
    sleeps: list[float] = []
    call_with_retry_rules(lambda: outcomes.pop(0), sleep=sleeps.append)
    assert sleeps == [7.0]
