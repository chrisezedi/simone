"""Judge calibration items: Simone's fact as input, the owner's grade as the expected output."""

from datetime import UTC, datetime

from agents.research.evals.judges.calibration import (
    GradedFact,
    dataset_name,
    grounded_item,
    true_item,
)
from agents.research.pipeline.schemas import Brief, Cited, Claim, KeyPoint, Quote, Source

TRACE = "a" * 32


def claim(*source_ids: str) -> Claim:
    return Claim(
        id="C9",
        text="Airplane mode does not necessarily turn off Wi-Fi.",
        quotes=[Quote(source_id=s, text=f"quote from {s}") for s in source_ids],
        source_ids=list(source_ids),
        support="corroborated" if len(source_ids) > 1 else "single_source",
        disputed=False,
        hook_potential=False,
    )


def brief(c: Claim) -> Brief:
    return Brief(
        topic="What happens in airplane mode?",
        topic_type="evergreen",
        researched_at=datetime(2026, 11, 25, tzinfo=UTC),
        summary=Cited(text="s", claim_ids=["C9"]),
        angle=Cited(text="a", claim_ids=["C9"]),
        claims=[c] * 8,
        key_points=[KeyPoint(id=f"K{n}", text="k", claim_ids=["C9"]) for n in range(1, 6)],
        caveats=[],
        sources=[
            Source(id="S3", title="CNA", url="https://cna.sg", publisher="channelnewsasia.com"),
            Source(id="S7", title="BI", url="https://bi.com", publisher="businessinsider.com"),
        ],
    )


GRADE = GradedFact("C9", matches_quote="pass", true="fail", note="Pixel only.")


def test_dataset_names_follow_judge_and_split() -> None:
    assert dataset_name("true", "dev") == "simone/judges/factual-accuracy/dev"
    assert dataset_name("grounded", "validation") == "simone/judges/grounded/validation"


def test_true_item_holds_only_the_topic_and_the_fact() -> None:
    c = claim("S3", "S7")
    item = true_item(TRACE, brief(c), c, GRADE, 1, "run4")
    assert item.id == f"true-{TRACE}-C9"
    assert item.input == {"topic": "What happens in airplane mode?", "fact": c.text}
    assert item.expected_output == {"grade": "fail", "note": "Pixel only."}
    assert item.metadata == {"trace_id": TRACE, "claim_id": "C9", "brief": 1, "run": "run4"}


def test_grounded_item_holds_the_quotes_and_the_pages_simone_read() -> None:
    c = claim("S3", "S7")
    pages = {"S3": "CNA page text.", "S7": "BI page text.", "S1": "not cited"}
    item = grounded_item(TRACE, brief(c), c, GRADE, pages, 1, "run4")
    assert item.id == f"grounded-{TRACE}-C9"
    assert item.input == {
        "fact": c.text,
        "quotes": [
            {"source_id": "S3", "publisher": "channelnewsasia.com", "text": "quote from S3"},
            {"source_id": "S7", "publisher": "businessinsider.com", "text": "quote from S7"},
        ],
        "pages": {"S3": "CNA page text.", "S7": "BI page text."},
    }
    assert item.expected_output == {"grade": "pass", "note": "Pixel only."}
    assert item.missing_pages == 0


def test_a_quoted_source_without_a_saved_page_is_null_and_counted() -> None:
    c = claim("S3", "S7")
    item = grounded_item(TRACE, brief(c), c, GRADE, {"S3": "CNA page text."}, 1, "run4")
    assert isinstance(item.input, dict)
    assert item.input["pages"] == {"S3": "CNA page text.", "S7": None}
    assert item.missing_pages == 1
