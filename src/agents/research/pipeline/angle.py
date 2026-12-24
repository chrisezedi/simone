"""The angle question: the one question a brief is researched to answer (ADR 0040).

There are two ways to get it:

- **The owner's question.** A topic that ends in "?" always is one; that is decided here, in
  code, with no model. The plan model may also read a topic as a question. Either way the
  question is the topic itself, copied word for word: no model ever writes it.
- **Simone's angle.** For any other topic, a quick scan (2 broad searches) comes back and
  ``choose_angle`` (``simone/choose_angle``) picks one question a 60-120 second video can
  answer, given today's date and the start of each scan page. The scan's pages are used only to
  choose; none of their text becomes a fact.
"""

from dataclasses import dataclass, replace
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator

from agents.research.pipeline.llm_protocol import StructuredLLM
from agents.research.pipeline.schemas import AngleSource
from agents.research.pipeline.search_stage import SourceDoc
from agents.research.pipeline.untrusted import first_angle_block, source_block
from core.prompt_store import FetchedPrompt

QUESTION_MARK = "?"
MAX_QUESTION_CHARS = 200
# How much of each scan page the angle chooser reads: enough to see what the page is about.
# Two searches can bring back about 200,000 characters of page text, far more than it needs.
SCAN_EXCERPT_CHARS = 1500


@dataclass(frozen=True)
class AngleQuestion:
    """The question a brief answers, and who asked it."""

    text: str
    source: AngleSource


# Why the research for an angle came up short: no usable page, or fewer facts than a brief needs.
ShortfallKind = Literal["no_usable_sources", "too_few_facts"]

# What the board shows (and the brief stores, in ``first_angle_failure``) about why Simone's
# first angle didn't work. Stored rather than worked out when read, so the panel shows exactly
# what happened even if this wording changes later.
_FAILURE_WORDS: dict[ShortfallKind, str] = {
    "no_usable_sources": "No usable sources found",
    "too_few_facts": "Not enough facts found",
}


def first_angle_failure_words(shortfall_kind: ShortfallKind) -> str:
    """Why the first angle didn't work, in the plain words stored on the brief and shown."""
    return _FAILURE_WORDS[shortfall_kind]


@dataclass(frozen=True)
class FirstAngle:
    """Simone's first angle, when it came up short: the question and why, in plain words
    (``first_angle_failure_words``). Choosing a second angle is told both (ADR 0042)."""

    question: str
    failure: str


def is_owner_question_by_mark(topic: str) -> bool:
    """The "?" shortcut: a topic ending in "?" (spaces trimmed) is always the owner's question."""
    return topic.strip().endswith(QUESTION_MARK)


def check_question_text(value: str) -> str:
    """Simone's question, trimmed, if it is one line, at most ``MAX_QUESTION_CHARS`` characters and
    ends with a question mark. Raises ``ValueError`` saying which rule it broke."""
    question = value.strip()
    if not question:
        raise ValueError("question must not be empty")
    if len(question) > MAX_QUESTION_CHARS:
        raise ValueError(f"question longer than {MAX_QUESTION_CHARS} characters")
    if "\n" in question:
        raise ValueError("question must be one line")
    if not question.endswith(QUESTION_MARK):
        raise ValueError("question must end with a question mark")
    return question


class ChooseAngleOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str

    # String length is not expressible in strict mode, so the validator enforces it.
    @field_validator("question")
    @classmethod
    def _check_question(cls, value: str) -> str:
        return check_question_text(value)


def scan_excerpts_block(scan_pages: list[SourceDoc]) -> str:
    """Each scan page's title and first ``SCAN_EXCERPT_CHARS`` characters, fenced as untrusted
    data exactly as extract fences page text (``source_block``)."""
    excerpts = [
        source_block(replace(page, text=page.text[:SCAN_EXCERPT_CHARS])) for page in scan_pages
    ]
    return "<scan>\n" + "\n".join(excerpts) + "\n</scan>"


def choose_angle(
    topic: str,
    *,
    today: date,
    scan_pages: list[SourceDoc],
    llm: StructuredLLM,
    prompt: FetchedPrompt,
    first_angle: FirstAngle | None = None,
) -> str:
    """Simone's one question for ``topic``, chosen from the quick scan with ``prompt``
    (``simone/choose_angle``).

    Given ``first_angle`` (Simone's first question came up short), it chooses a second, different
    question from the same scan; the message then adds a fenced ``<first_angle>`` block. Without
    it the message is exactly the first choice's.
    """
    first_angle_part = (
        ""
        if first_angle is None
        else first_angle_block(first_angle.question, first_angle.failure) + "\n"
    )
    output = llm.structured(
        "choose_angle",
        system=prompt.text,
        user=(
            f"<topic>{topic}</topic>\n<today>{today.isoformat()}</today>\n"
            f"{first_angle_part}{scan_excerpts_block(scan_pages)}"
        ),
        schema=ChooseAngleOutput,
    )
    return output.question
