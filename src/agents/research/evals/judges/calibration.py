"""Judge calibration datasets: Simone's output as input, the owner's grade as expected output.

This follows Langfuse's judge-calibration workflow: a ground-truth dataset whose items hold what
the judge should look at plus the label a human gave it; each judge version then runs over it as
an experiment, and its verdicts are compared with the expected output.

One item per fact of a graded run (owner, 2026-11-26), frozen at build time so every judge
version is tested on exactly the same facts:

- ``simone/judges/factual-accuracy/<split>`` (M3): the brief's topic and the fact. Nothing
  else, so the judge stays independent of Simone's sources.
- ``simone/judges/grounded/<split>`` (M2): the fact, its quotes and the page text Simone read for
  each quoted source.

The expected output is ``{"grade": "pass" | "fail" | "unsure", "note": str}``.
"""

from dataclasses import dataclass
from typing import Literal

from pydantic import JsonValue

from agents.research.pipeline.schemas import Brief, Claim

Judge = Literal["true", "grounded"]
JUDGES: tuple[Judge, ...] = ("true", "grounded")

DESCRIPTIONS: dict[Judge, str] = {
    "true": "M3 judge calibration: each item is one fact from a graded Simone run (topic + fact); "
    "the expected output is the owner's 'true' grade.",
    "grounded": "M2 judge calibration: each item is one fact with its quotes and the page text "
    "Simone read; the expected output is the owner's 'matches its quote' grade.",
}


# Dataset folder names as the owner wants to see them in Langfuse (2026-11-26).
FOLDERS: dict[Judge, str] = {"true": "factual-accuracy", "grounded": "grounded"}


def dataset_name(judge: Judge, split: str) -> str:
    return f"simone/judges/{FOLDERS[judge]}/{split}"


@dataclass(frozen=True)
class CalibrationItem:
    id: str
    input: JsonValue
    expected_output: JsonValue
    metadata: JsonValue
    missing_pages: int = 0  # quoted sources with no saved page text (grounded items only)


@dataclass(frozen=True)
class GradedFact:
    """The owner's grades for one fact (from the grading file)."""

    claim_id: str
    matches_quote: str
    true: str
    note: str


def _metadata(trace_id: str, claim: Claim, brief_number: int, run: str) -> JsonValue:
    return {"trace_id": trace_id, "claim_id": claim.id, "brief": brief_number, "run": run}


def true_item(
    trace_id: str, brief: Brief, claim: Claim, grade: GradedFact, brief_number: int, run: str
) -> CalibrationItem:
    return CalibrationItem(
        id=f"true-{trace_id}-{claim.id}",
        input={"topic": brief.topic, "fact": claim.text},
        expected_output={"grade": grade.true, "note": grade.note},
        metadata=_metadata(trace_id, claim, brief_number, run),
    )


def grounded_item(
    trace_id: str,
    brief: Brief,
    claim: Claim,
    grade: GradedFact,
    pages: dict[str, str],
    brief_number: int,
    run: str,
) -> CalibrationItem:
    """``pages`` maps source id to the page text Simone read; a source with no saved page is
    given as ``null`` (the M2 eval treats it as unavailable, never as a failure)."""
    publishers = {s.id: s.publisher for s in brief.sources}
    quotes: list[JsonValue] = [
        {"source_id": q.source_id, "publisher": publishers.get(q.source_id), "text": q.text}
        for q in claim.quotes
    ]
    cited = dict.fromkeys(q.source_id for q in claim.quotes)
    page_texts: dict[str, JsonValue] = {sid: pages.get(sid) for sid in cited}
    return CalibrationItem(
        id=f"grounded-{trace_id}-{claim.id}",
        input={"fact": claim.text, "quotes": quotes, "pages": page_texts},
        expected_output={"grade": grade.matches_quote, "note": grade.note},
        metadata=_metadata(trace_id, claim, brief_number, run),
        missing_pages=sum(1 for v in page_texts.values() if v is None),
    )
