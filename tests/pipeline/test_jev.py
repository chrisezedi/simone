"""Jev client unit tests. No network: an httpx2 MockTransport stands in for OpenRouter."""

import json
from dataclasses import dataclass, field

import httpx2
import pytest

from agents.research.pipeline.jev import (
    DECISIONS_URL,
    SUPPORT_FALSE,
    SUPPORT_TRUE,
    JevClient,
    JevError,
    support_wording_id,
)
from core.config import JEV_MODEL
from core.costs import metered

API_KEY = "sk-or-test-SECRET-123"
CLAIM = "Honey bees can see ultraviolet light."

Reply = httpx2.Response | Exception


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


def build(*replies: Reply) -> tuple[JevClient, Harness]:
    harness = Harness(list(replies))
    http = httpx2.Client(transport=httpx2.MockTransport(harness.handler))
    return JevClient(API_KEY, http_client=http, sleep=harness.sleeps.append), harness


def answers(*nouls: float) -> httpx2.Response:
    body = {
        "answers": {
            f"passage_{n}_supports_claim": {"type": "noul", "noul": value}
            for n, value in enumerate(nouls, start=1)
        },
        "usage": {"input_tokens": 100, "output_tokens": 4},
    }
    return httpx2.Response(200, json=body)


def test_model_is_pinned() -> None:
    assert JEV_MODEL == "typesafe/jev-1.14"


def test_one_request_with_every_passage_in_the_state_and_one_question_each() -> None:
    client, harness = build(answers(0.95, 0.05))
    assert client.support(CLAIM, ["first passage", "second passage"]) == [0.95, 0.05]
    [request] = harness.requests
    assert str(request.url) == DECISIONS_URL
    assert request.method == "POST"
    assert request.headers["authorization"] == f"Bearer {API_KEY}"
    body = harness.body()
    assert body["model"] == JEV_MODEL
    assert body["state"] == {
        "claim": CLAIM,
        "passage_1": "first passage",
        "passage_2": "second passage",
    }
    questions = body["questions"]
    assert isinstance(questions, dict)
    assert list(questions) == ["passage_1_supports_claim", "passage_2_supports_claim"]
    second = questions["passage_2_supports_claim"]
    assert second == {
        "type": "noul",
        # Corroboration wording (spot-check 2026-11-25: the strict wording kept 2 of 20 good
        # quotes; this one kept 17 of 20 and still removed clear mismatches).
        "instructions": (
            "Does `passage_2` confirm the same main point as `claim`, at the same strength?"
        ),
        "criteria": {"true": SUPPORT_TRUE, "false": SUPPORT_FALSE},
    }
    assert "small details" in SUPPORT_TRUE.lower()
    assert "may happen" in SUPPORT_FALSE.lower()


def test_no_passages_makes_no_request() -> None:
    client, harness = build()
    assert client.support(CLAIM, []) == []
    assert harness.requests == []


@pytest.mark.parametrize(
    "first",
    [
        httpx2.Response(429),
        httpx2.Response(500),
        httpx2.Response(503),
        httpx2.ReadTimeout("slow"),
        httpx2.ConnectError("down"),
    ],
)
def test_one_retry_after_a_transient_failure(first: Reply) -> None:
    client, harness = build(first, answers(0.9))
    assert client.support(CLAIM, ["p"]) == [0.9]
    assert len(harness.requests) == 2
    assert harness.sleeps == [1.0]


@pytest.mark.parametrize(
    ("replies", "reason"),
    [
        ((httpx2.Response(500), httpx2.Response(502)), "http 502"),
        ((httpx2.ReadTimeout("slow"), httpx2.ReadTimeout("slow")), "timeout"),
        ((httpx2.ConnectError("down"), httpx2.ConnectError("down")), "connection error"),
    ],
)
def test_second_transient_failure_raises(replies: tuple[Reply, Reply], reason: str) -> None:
    client, harness = build(*replies)
    with pytest.raises(JevError) as caught:
        client.support(CLAIM, ["p"])
    assert caught.value.error_detail() == f"jev: {reason}"
    assert len(harness.requests) == 2


@pytest.mark.parametrize("code", [400, 401, 402, 403, 404])
def test_client_errors_are_not_retried(code: int) -> None:
    client, harness = build(httpx2.Response(code, json={"error": {"message": API_KEY}}))
    with pytest.raises(JevError) as caught:
        client.support(CLAIM, ["p"])
    assert caught.value.error_detail() == f"jev: http {code}"
    assert API_KEY not in str(caught.value)
    assert len(harness.requests) == 1


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"{}",
        b'{"answers": {}}',
        b'{"answers": {"passage_1_supports_claim": {"type": "noul"}}}',
        b'{"answers": {"passage_1_supports_claim": {"type": "noul", "noul": "high"}}}',
        b'{"answers": {"passage_1_supports_claim": {"type": "noul", "noul": 1.5}}}',
        b'{"answers": {"passage_1_supports_claim": {"type": "choice", "noul": 0.5}}}',
    ],
)
def test_malformed_response_raises_without_retry(body: bytes) -> None:
    client, harness = build(httpx2.Response(200, content=body))
    with pytest.raises(JevError) as caught:
        client.support(CLAIM, ["p"])
    assert caught.value.error_detail() == "jev: malformed response"
    assert len(harness.requests) == 1


def test_each_response_cost_is_added_to_the_run_meter() -> None:
    client, _ = build(answers(0.9))  # the helper's body reports no cost
    with metered() as meter:
        client.support(CLAIM, ["p"])
    assert meter.summary()["jev"] is None

    paid = httpx2.Response(
        200,
        json={
            "answers": {"passage_1_supports_claim": {"type": "noul", "noul": 0.9}},
            "usage": {"input_tokens": 100, "cost": 0.0002},
        },
    )
    client, _ = build(paid)
    with metered() as meter:
        client.support(CLAIM, ["p"])
    assert meter.summary()["jev"] == 0.0002


def test_wording_fingerprint_is_short_and_stable() -> None:
    first = support_wording_id()
    assert len(first) == 8
    assert first == support_wording_id()
