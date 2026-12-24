"""Fake judges for the judges gate: Jev, the factual judge's Exa search and its LLM. No network."""

import threading
from dataclasses import dataclass, field

from pydantic import BaseModel

from agents.research.evals.judges.factual_accuracy import JudgeAnswer
from agents.research.pipeline.gate import GateJudges
from agents.research.pipeline.jev import JevError
from agents.research.search.exa_search import SearchError, SearchResponse
from core.config import JUDGE_TRUE_PIN
from core.costs import add_cost
from core.llm.errors import LLMCallError, StepName
from core.prompt_store import FetchedPrompt


@dataclass
class FakeJev:
    """Backs every passage, unless the fact is listed with another score or as an error."""

    scores: dict[str, float] = field(default_factory=dict)
    errors: set[str] = field(default_factory=set)
    lock: threading.Lock = field(default_factory=threading.Lock)
    asked: list[str] = field(default_factory=list)
    # "Does the sentence say no more than its facts?": the score per sentence (default 0.9, a
    # faithful one), the sentences that fail with an outage, and every sentence asked.
    sentence_scores: dict[str, float] = field(default_factory=dict)
    # The score of one sentence on exactly these facts, when it differs from its usual score.
    scores_on_facts: dict[tuple[str, tuple[str, ...]], float] = field(default_factory=dict)
    sentence_errors: set[str] = field(default_factory=set)
    asked_sentences: list[tuple[str, list[str]]] = field(default_factory=list)

    def support(self, claim: str, passages: list[str]) -> list[float]:
        with self.lock:
            self.asked.append(claim)
        if claim in self.errors:
            raise JevError("http 503")
        add_cost("jev", 0.001)
        return [self.scores.get(claim, 0.9)] * len(passages)

    def sentence_within_facts(self, sentence: str, facts: list[str]) -> float:
        with self.lock:
            self.asked_sentences.append((sentence, facts))
        if sentence in self.sentence_errors:
            raise JevError("http 503")
        add_cost("jev", 0.001)
        usual_score = self.sentence_scores.get(sentence, 0.9)
        return self.scores_on_facts.get((sentence, tuple(facts)), usual_score)


@dataclass
class FakeJudgeSearch:
    error_for_fact: str | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)
    asked: list[str] = field(default_factory=list)

    def search(self, query: str) -> SearchResponse:
        with self.lock:
            self.asked.append(query)
        # The judge searches for fact_search_query(topic, fact), so a failing fact is found inside
        # the query.
        if self.error_for_fact is not None and self.error_for_fact in query:
            raise SearchError("http", "boom", 500)
        return SearchResponse([], 0.002)


@dataclass
class FakeJudgeLLM:
    """Passes every fact with a source, unless the fact has another verdict or an error."""

    verdicts: dict[str, str] = field(default_factory=dict)
    errors: dict[str, LLMCallError] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)
    asked: list[str] = field(default_factory=list)
    systems: list[str] = field(default_factory=list)

    def structured[T: BaseModel](
        self, step: StepName, *, system: str, user: str, schema: type[T]
    ) -> T:
        assert step == "judge_true"
        fact = user.split("<fact>")[1].split("</fact>")[0]
        with self.lock:
            self.asked.append(fact)
            self.systems.append(system)
        if fact in self.errors:
            raise self.errors[fact]
        add_cost("llm", 0.03)
        answer = JudgeAnswer.model_validate(
            {
                "verdict": self.verdicts.get(fact, "pass"),
                "reason": f"reason for {fact}",
                "sources": [{"url": "https://ev.com", "title": "Ev", "line": "a line"}],
            }
        )
        return schema.model_validate(answer.model_dump())


def fake_judges(
    prompt: FetchedPrompt,
    *,
    llm: FakeJudgeLLM | None = None,
    jev: FakeJev | None = None,
    search: FakeJudgeSearch | None = None,
) -> GateJudges:
    return GateJudges(
        search=search or FakeJudgeSearch(),
        llm=llm or FakeJudgeLLM(),
        prompt=prompt,
        jev=jev or FakeJev(),
        m3_pin=JUDGE_TRUE_PIN,
    )


@dataclass
class FakeGate:
    """A ``GateFactory`` over fake judges that records the judge prompts it was given."""

    llm: FakeJudgeLLM = field(default_factory=FakeJudgeLLM)
    jev: FakeJev = field(default_factory=FakeJev)
    search: FakeJudgeSearch = field(default_factory=FakeJudgeSearch)
    prompts: list[FetchedPrompt] = field(default_factory=list)

    def __call__(self, prompt: FetchedPrompt) -> GateJudges:
        self.prompts.append(prompt)
        return fake_judges(prompt, llm=self.llm, jev=self.jev, search=self.search)
