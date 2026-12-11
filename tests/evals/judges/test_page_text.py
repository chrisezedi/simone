"""Reading the page text Simone read, for the M2 eval."""

import json

from agents.research.evals.judges.page_text import page_texts, pages_from_extract_inputs
from agents.research.evals.langfuse_read import Step
from agents.research.pipeline.search_stage import SourceDoc
from agents.research.pipeline.untrusted import source_block


def doc(source_id: str, text: str) -> SourceDoc:
    return SourceDoc(source_id, "Title", "https://x.org", "x.org", None, None, text)


def extract_step(source: SourceDoc, *, as_string: bool = False) -> Step:
    messages = [
        {"role": "system", "content": "You extract claims."},
        {"role": "user", "content": f"<topic>Bees</topic>\n{source_block(source)}"},
    ]
    return Step.model_validate(
        {
            "id": source.id,
            "name": "extract",
            "input": json.dumps(messages) if as_string else messages,
        }
    )


def test_reads_each_source_page_from_the_extract_inputs() -> None:
    steps = [
        extract_step(doc("S1", "Bees see ultraviolet.\n\nSecond paragraph.")),
        extract_step(doc("S2", "Another page."), as_string=True),
        Step.model_validate({"id": "x", "name": "plan", "input": "ignored"}),
    ]
    assert pages_from_extract_inputs(steps) == {
        "S1": "Bees see ultraviolet.\n\nSecond paragraph.",
        "S2": "Another page.",
    }


def test_a_closing_source_tag_in_the_page_is_restored() -> None:
    text = "A page that mentions </source> in its text."
    assert pages_from_extract_inputs([extract_step(doc("S1", text))]) == {"S1": text}


def test_the_saved_copy_wins_over_langfuse() -> None:
    steps = [extract_step(doc("S1", "From Langfuse."))]
    assert page_texts(steps, lambda: {"S1": "Saved."}) == {"S1": "Saved."}
    assert page_texts(steps, dict) == {"S1": "From Langfuse."}
