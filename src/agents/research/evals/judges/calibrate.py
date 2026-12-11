"""Calibrate a judge: run it as a Langfuse experiment over its calibration dataset and mark every
verdict against the owner's grade (Langfuse's judge-calibration workflow).

- The **task** is the judge. It reads an item's input (never the expected output) and returns
  its verdict.
- The **item evaluator** compares that verdict with the owner's grade (the item's expected
  output). It scores ``verdict`` (the judge's answer) and ``agreement``: ``agree``,
  ``false_pass`` (the judge passed what the owner failed), ``false_fail``, or ``not_compared``
  (either side said unsure).
- The **run evaluator** totals the run: the agreement rate where both sides said pass or fail,
  false passes, false fails and unsure counts.

Each judge version is its own named run, so Langfuse's experiment comparison shows what a change
fixed and what it broke.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, JsonValue, TypeAdapter, ValidationError

from agents.research.evals.judges.factual_accuracy import FactSearch, JudgeLLM, judge_fact
from agents.research.evals.judges.grounding import ground_fact
from agents.research.pipeline.jev import PassageSupport
from agents.research.pipeline.schemas import Quote
from core.prompt_store import FetchedPrompt

Grade = Literal["pass", "fail", "unsure"]
Agreement = Literal["agree", "false_pass", "false_fail", "not_compared"]

_JSON: TypeAdapter[JsonValue] = TypeAdapter(JsonValue)


class Expected(BaseModel):
    """The owner's grade, as stored in the calibration item's expected output."""

    grade: Grade
    note: str = ""


class FactualInput(BaseModel):
    topic: str
    fact: str


class ItemQuote(BaseModel):
    source_id: str
    publisher: str | None = None
    text: str


class GroundedInput(BaseModel):
    fact: str
    quotes: list[ItemQuote]
    pages: dict[str, str | None]


class JudgeOutput(BaseModel):
    """What a judge task returns for one item."""

    verdict: Grade
    comment: str
    details: JsonValue = None


def agreement(verdict: Grade, expected: Grade) -> Agreement:
    if verdict == "unsure" or expected == "unsure":
        return "not_compared"
    if verdict == expected:
        return "agree"
    return "false_pass" if verdict == "pass" else "false_fail"


def parse[T: BaseModel](model: type[T], value: object) -> T:
    """Validate an SDK value (a dataset item's input or expected output) into ``model``."""
    try:
        return model.model_validate(_JSON.validate_python(value))
    except ValidationError as error:
        raise ValueError(f"unexpected item shape for {model.__name__}: {error}") from None


def factual_accuracy_task(
    *, search: FactSearch, llm: JudgeLLM, prompt: FetchedPrompt
) -> Callable[[object], JudgeOutput]:
    """The M3 judge as a task: only the topic and the fact reach it."""

    def run(item_input: object) -> JudgeOutput:
        given = parse(FactualInput, item_input)
        result = judge_fact("fact", given.topic, given.fact, search=search, llm=llm, prompt=prompt)
        return JudgeOutput(
            verdict=result.verdict,
            comment=result.comment(),
            details={
                "sources": [s.model_dump() for s in result.sources],
                "query": result.query,
                "result_urls": list(result.result_urls),
            },
        )

    return run


def grounded_task(*, jev: PassageSupport) -> Callable[[object], JudgeOutput]:
    """The M2 judge as a task: the fact, its quotes and the pages Simone read."""

    def run(item_input: object) -> JudgeOutput:
        given = parse(GroundedInput, item_input)
        quotes = [Quote(source_id=q.source_id, text=q.text) for q in given.quotes]
        result = ground_fact("fact", given.fact, quotes, given.pages, jev)
        publishers = {q.source_id: q.publisher or "?" for q in given.quotes}
        return JudgeOutput(
            verdict=result.verdict,
            comment=result.comment(publishers),
            details={
                "quotes": [
                    {"source_id": q.source_id, "status": q.status, "noul": q.noul}
                    for q in result.quotes
                ]
            },
        )

    return run


@dataclass(frozen=True)
class ItemMark:
    """One item's verdict marked against the owner's grade."""

    verdict: Grade
    expected: Grade
    agreement: Agreement
    comment: str
    note: str


def mark(output: object, expected_output: object) -> ItemMark:
    judged = parse(JudgeOutput, output)
    expected = parse(Expected, expected_output)
    return ItemMark(
        verdict=judged.verdict,
        expected=expected.grade,
        agreement=agreement(judged.verdict, expected.grade),
        comment=judged.comment,
        note=expected.note,
    )


@dataclass(frozen=True)
class RunTotals:
    items: int
    compared: int
    agreed: int
    false_pass: int
    false_fail: int
    judge_unsure: int
    human_unsure: int

    @property
    def agreement_rate(self) -> float | None:
        return self.agreed / self.compared if self.compared else None


def totals(marks: Sequence[ItemMark]) -> RunTotals:
    return RunTotals(
        items=len(marks),
        compared=sum(1 for m in marks if m.agreement != "not_compared"),
        agreed=sum(1 for m in marks if m.agreement == "agree"),
        false_pass=sum(1 for m in marks if m.agreement == "false_pass"),
        false_fail=sum(1 for m in marks if m.agreement == "false_fail"),
        judge_unsure=sum(1 for m in marks if m.verdict == "unsure"),
        human_unsure=sum(1 for m in marks if m.expected == "unsure"),
    )


def run_metadata(
    judge: str,
    model: str | None,
    prompt: FetchedPrompt | None,
    *,
    wording: str | None = None,
) -> Mapping[str, str]:
    """Experiment metadata (Langfuse wants string values): which model and which instructions a
    run used (a Langfuse prompt version, or for Jev the fingerprint of its question wording)."""
    meta = {"judge": judge}
    if model is not None:
        meta["model"] = model
    if prompt is not None:
        meta["prompt"] = f"{prompt.name} v{prompt.version}"
    if wording is not None:
        meta["question_wording"] = wording
    return meta


@dataclass(frozen=True)
class Consistency:
    """How stable a judge is across repeated runs on the same items (``simone.md`` Phase 4).

    A fact **flips** when its verdicts are not all the same across the runs (pass in one, fail or
    unsure in another). Facts missing from any run (an error there) are left out and listed."""

    runs: int
    compared: int
    flipped: tuple[str, ...]
    missing: tuple[str, ...]

    @property
    def flip_rate(self) -> float | None:
        return len(self.flipped) / self.compared if self.compared else None


def consistency(runs: Sequence[Mapping[str, Grade]]) -> Consistency:
    """Compare repeated runs' verdicts, each keyed by dataset item id."""
    if len(runs) < 2:
        raise ValueError("consistency needs at least two runs")
    every = sorted(set().union(*runs))
    in_all = [item for item in every if all(item in run for run in runs)]
    return Consistency(
        runs=len(runs),
        compared=len(in_all),
        flipped=tuple(i for i in in_all if len({run[i] for run in runs}) > 1),
        missing=tuple(i for i in every if i not in in_all),
    )


def threshold_check(
    value: float | None, *, at_least: float | None = None, at_most: float | None = None
) -> str:
    """Say whether a reliability metric meets its threshold, in words for the run printout."""
    if value is None:
        return "not measured"
    if at_least is not None:
        ok = value >= at_least
        return f"{'meets' if ok else 'BELOW'} the {at_least:.0%} minimum"
    if at_most is not None:
        ok = value <= at_most
        return f"{'within' if ok else 'ABOVE'} the {at_most:.0%} maximum"
    raise ValueError("give at_least or at_most")


def trust_problems(
    agreement_rate: float | None,
    flip_rate: float | None,
    *,
    min_agreement: float,
    max_flip_rate: float,
) -> list[str]:
    """Why a judge run is not trusted (empty when it meets the reliability thresholds). A flip
    rate of ``None`` (a single run) is not measured, so it is not held against the judge."""
    found: list[str] = []
    if agreement_rate is None:
        found.append("agreement could not be measured")
    elif agreement_rate < min_agreement:
        found.append(f"agreement {agreement_rate:.0%} is below the {min_agreement:.0%} minimum")
    if flip_rate is not None and flip_rate > max_flip_rate:
        found.append(f"flip rate {flip_rate:.0%} is above the {max_flip_rate:.0%} maximum")
    return found
