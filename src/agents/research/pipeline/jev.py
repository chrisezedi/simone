"""Jev (TypeSafe's System One model) via OpenRouter's Decisions API: does a passage back a claim?

One request per claim: the claim and every passage go in the state as named fields, and one
Noul question per passage asks whether that passage supports the claim. Code decides what to do
with the answers (the M2 eval, ``agents.research.evals.judges.grounding``).

A second question, kept apart so the first one's wording stays as calibrated, asks whether a
sentence says no more than the facts it rests on (the main answer's check).

Retry: one retry, after 1 s, on 408/429/5xx, a timeout or a connection error. Anything else, or
a second failure, raises ``JevError``. Response bodies and the key are never logged or kept.
"""

import hashlib
import time
from collections.abc import Callable
from typing import Literal, Protocol

import httpx2
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from core.config import JEV_MODEL
from core.costs import add_cost

DECISIONS_URL = "https://openrouter.ai/api/alpha/decisions"
TIMEOUT_SECONDS = 30.0
RETRY_DELAY_SECONDS = 1.0
RETRYABLE_STATUSES = frozenset({408, 429, 500, 502, 503, 504})

# Corroboration wording: does a second source confirm the claim's main point? (Spot-check of 27
# removed quotes, 2026-11-25: the earlier "every detail" wording kept 2 of 20 good quotes; this
# one kept 17 of 20 and still scored clear mismatches low.) Strength still counts: "may" vs "will".
SUPPORT_INSTRUCTIONS = (
    "Does `{passage}` confirm the same main point as `claim`, at the same strength?"
)
SUPPORT_TRUE = (
    "The passage states the claim's main point, at least as firmly. Small details in the claim "
    "that the passage simply does not mention (a name, a place, a date, a setting) do not "
    "matter, as long as the passage does not contradict them"
)
SUPPORT_FALSE = (
    "The passage is about a different point, contradicts the claim, or is weaker than it: for "
    "example the passage says something may happen and the claim states it as fact, or the "
    "passage is about animals and the claim is about people"
)


# "Says no more than its facts" wording, for the main answer's sentence. The passage wording above
# forgives a place the passage does not mention, which is exactly what an overreaching sentence
# does, so this question has its own wording. Tested 2026-12-16 on 11 sentences, twice each:
# overreaching ones scored 0.12 or less, faithful ones 0.72 or more.
SENTENCE_INSTRUCTIONS = "Do the `facts`, read together, support everything that `sentence` says?"
SENTENCE_TRUE = (
    "Every part of the sentence follows from the facts, in the same or plainer words. The "
    "sentence covers no more places, peoples, times or cases than the facts do, gives no reason "
    "or cause the facts do not give, and is no more certain than they are"
)
SENTENCE_FALSE = (
    "The sentence says more than the facts: for example it speaks about all or many cases when "
    "the facts are about one group or place, states as certain what the facts say is thought or "
    "may be so, or adds a reason, cause or purpose that the facts do not give"
)


def support_wording_id() -> str:
    """A short fingerprint of the question wording above: changes whenever the wording does, so
    each M2 eval run records exactly which wording it used (TypeSafe advises keeping the wording
    in one place in code; git keeps its history)."""
    wording = "\n".join((SUPPORT_INSTRUCTIONS, SUPPORT_TRUE, SUPPORT_FALSE))
    return hashlib.sha256(wording.encode()).hexdigest()[:8]


def sentence_wording_id() -> str:
    """A short fingerprint of the sentence question's wording, like ``support_wording_id``."""
    wording = "\n".join((SENTENCE_INSTRUCTIONS, SENTENCE_TRUE, SENTENCE_FALSE))
    return hashlib.sha256(wording.encode()).hexdigest()[:8]


class JevError(Exception):
    """A failed Jev call after its retry. Never contains the API key or a response body."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(self.error_detail())

    def error_detail(self) -> str:
        """The ``briefs.error_detail`` string: ``jev: <reason>``."""
        return f"jev: {self.reason}"


class PassageSupport(Protocol):
    def support(self, claim: str, passages: list[str]) -> list[float]:
        """For each passage, the probability (0..1) that it supports ``claim``."""
        ...


class PassageAndSentenceSupport(PassageSupport, Protocol):
    """Everything the judges gate and the main answer's check ask Jev."""

    def sentence_within_facts(self, sentence: str, facts: list[str]) -> float:
        """The probability (0..1) that ``sentence`` says no more than ``facts`` say together."""
        ...


class _Criteria(BaseModel):
    true: str
    false: str


class _Question(BaseModel):
    type: Literal["noul"] = "noul"
    instructions: str
    criteria: _Criteria


class _Request(BaseModel):
    model: str
    state: dict[str, str]
    questions: dict[str, _Question]


class _Answer(BaseModel):
    model_config = ConfigDict(extra="ignore")

    type: Literal["noul"]
    noul: float = Field(ge=0.0, le=1.0)


class _Usage(BaseModel):
    model_config = ConfigDict(extra="ignore")

    cost: float | None = None


class _Response(BaseModel):
    model_config = ConfigDict(extra="ignore")

    answers: dict[str, _Answer]
    usage: _Usage | None = None


def _passage_key(n: int) -> str:
    return f"passage_{n}"


def _question_key(n: int) -> str:
    return f"passage_{n}_supports_claim"


def _support_request(claim: str, passages: list[str], model: str = JEV_MODEL) -> _Request:
    state = {"claim": claim}
    questions: dict[str, _Question] = {}
    for n, passage in enumerate(passages, start=1):
        state[_passage_key(n)] = passage
        questions[_question_key(n)] = _Question(
            instructions=SUPPORT_INSTRUCTIONS.format(passage=_passage_key(n)),
            criteria=_Criteria(true=SUPPORT_TRUE, false=SUPPORT_FALSE),
        )
    return _Request(model=model, state=state, questions=questions)


_SENTENCE_QUESTION_KEY = "facts_support_sentence"


def _sentence_request(sentence: str, facts: list[str], model: str = JEV_MODEL) -> _Request:
    return _Request(
        model=model,
        state={"sentence": sentence, "facts": "\n".join(facts)},
        questions={
            _SENTENCE_QUESTION_KEY: _Question(
                instructions=SENTENCE_INSTRUCTIONS,
                criteria=_Criteria(true=SENTENCE_TRUE, false=SENTENCE_FALSE),
            )
        },
    )


class JevClient:
    """``PassageAndSentenceSupport`` over OpenRouter's Decisions API, with the OpenRouter key."""

    def __init__(
        self,
        api_key: str,
        *,
        model: str = JEV_MODEL,
        http_client: httpx2.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._http = http_client or httpx2.Client(timeout=TIMEOUT_SECONDS)
        self._sleep = sleep

    def support(self, claim: str, passages: list[str]) -> list[float]:
        if not passages:
            return []
        parsed = self._ask(_support_request(claim, passages, self._model))
        nouls: list[float] = []
        for n in range(1, len(passages) + 1):
            answer = parsed.answers.get(_question_key(n))
            if answer is None:
                raise JevError("malformed response")
            nouls.append(answer.noul)
        return nouls

    def sentence_within_facts(self, sentence: str, facts: list[str]) -> float:
        parsed = self._ask(_sentence_request(sentence, facts, self._model))
        answer = parsed.answers.get(_SENTENCE_QUESTION_KEY)
        if answer is None:
            raise JevError("malformed response")
        return answer.noul

    def _ask(self, request: _Request) -> _Response:
        """Send one request, add its cost to the run, and read the answers."""
        content = self._post(request.model_dump_json())
        try:
            parsed = _Response.model_validate_json(content)
        except ValidationError:
            raise JevError("malformed response") from None
        add_cost("jev", parsed.usage.cost if parsed.usage else None)
        return parsed

    def _post(self, body: str) -> bytes:
        for attempt in (1, 2):
            reason = self._attempt(body)
            if isinstance(reason, bytes):
                return reason
            failure, retryable = reason
            if not retryable or attempt == 2:
                raise JevError(failure)
            self._sleep(RETRY_DELAY_SECONDS)
        raise AssertionError("unreachable")

    def _attempt(self, body: str) -> bytes | tuple[str, bool]:
        """The response body on success, else (reason, retryable)."""
        try:
            response = self._http.post(
                DECISIONS_URL,
                content=body,
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
                timeout=TIMEOUT_SECONDS,
            )
        except httpx2.TimeoutException:
            return "timeout", True
        except httpx2.TransportError:
            return "connection error", True
        if response.status_code != 200:
            return f"http {response.status_code}", response.status_code in RETRYABLE_STATUSES
        return response.content
