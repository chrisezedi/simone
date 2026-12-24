"""Jev client unit tests. No network: an httpx2 MockTransport stands in for OpenRouter."""

import json
from dataclasses import dataclass, field

import httpx2
import pytest

from agents.research.pipeline.jev import (
    DECISIONS_URL,
    SENTENCE_FALSE,
    SENTENCE_INSTRUCTIONS,
    SENTENCE_TRUE,
    SUPPORT_FALSE,
    SUPPORT_TRUE,
    JevClient,
    JevError,
    sentence_wording_id,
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


# --- "does the sentence say no more than its facts?" -------------------------------------------

SENTENCE = "Pyramids rose in many lands because people wanted to reach the sky."
FACTS = ["Maya pyramids held temples.", "Egyptian pyramids were royal tombs."]


def sentence_answer(noul: float) -> httpx2.Response:
    body = {
        "answers": {"facts_support_sentence": {"type": "noul", "noul": noul}},
        "usage": {"input_tokens": 100, "output_tokens": 4},
    }
    return httpx2.Response(200, json=body)


def test_the_sentence_question_is_sent_with_the_agreed_wording_and_state() -> None:
    client, harness = build(sentence_answer(0.8))
    assert client.sentence_within_facts(SENTENCE, FACTS) == 0.8
    [request] = harness.requests
    assert str(request.url) == DECISIONS_URL
    body = harness.body()
    assert body["model"] == JEV_MODEL
    assert body["state"] == {"sentence": SENTENCE, "facts": "\n".join(FACTS)}
    assert body["questions"] == {
        "facts_support_sentence": {
            "type": "noul",
            "instructions": (
                "Do the `facts`, read together, support everything that `sentence` says?"
            ),
            "criteria": {"true": SENTENCE_TRUE, "false": SENTENCE_FALSE},
        }
    }
    assert SENTENCE_INSTRUCTIONS.startswith("Do the `facts`")


def test_the_sentence_wording_is_exactly_what_was_tested() -> None:
    assert SENTENCE_TRUE == (
        "Every part of the sentence follows from the facts, in the same or plainer words. The "
        "sentence covers no more places, peoples, times or cases than the facts do, gives no "
        "reason or cause the facts do not give, and is no more certain than they are"
    )
    assert SENTENCE_FALSE == (
        "The sentence says more than the facts: for example it speaks about all or many cases "
        "when the facts are about one group or place, states as certain what the facts say is "
        "thought or may be so, or adds a reason, cause or purpose that the facts do not give"
    )


def test_the_passage_wording_and_its_fingerprint_are_left_alone() -> None:
    assert support_wording_id() == "c311fdc4"


def test_the_sentence_question_has_its_own_fingerprint() -> None:
    assert sentence_wording_id() != support_wording_id()
    assert len(sentence_wording_id()) == 8


def test_the_sentence_question_retries_once_like_the_passage_question() -> None:
    client, harness = build(httpx2.Response(503), sentence_answer(0.7))
    assert client.sentence_within_facts(SENTENCE, FACTS) == 0.7
    assert harness.sleeps == [1.0]


def test_the_sentence_question_fails_with_a_jev_error_on_a_bad_answer() -> None:
    client, _ = build(httpx2.Response(200, json={"answers": {}}))
    with pytest.raises(JevError) as caught:
        client.sentence_within_facts(SENTENCE, FACTS)
    assert caught.value.error_detail() == "jev: malformed response"


def test_the_sentence_question_adds_its_cost() -> None:
    body = {
        "answers": {"facts_support_sentence": {"type": "noul", "noul": 0.9}},
        "usage": {"cost": 0.004},
    }
    client, _ = build(httpx2.Response(200, json=body))
    with metered() as meter:
        client.sentence_within_facts(SENTENCE, FACTS)
    assert meter.spent["jev"] == pytest.approx(0.004)
