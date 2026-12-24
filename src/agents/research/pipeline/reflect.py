"""Reflect: one LLM call reviews a draft Brief against the rulebook and lists its problems.

The reflector sees the draft's text, the full text of every cited claim, each claim's quotes and
its sources' title, publisher and author. It never sees page text. Its problems are feedback for
the next revision, not stored verdicts.

The main answer is locked before the draft is written, so a problem no revision could fix without
changing the answer or its facts is set aside (``set_aside_problems_with_locked_answer``).
"""

import re
from collections.abc import Collection, Sequence
from html import escape
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from agents.research.pipeline.llm_protocol import StructuredLLM
from agents.research.pipeline.schemas import Brief, Cited, Claim
from agents.research.pipeline.search_stage import SourceDoc
from agents.research.rulebook import reviewer_criteria
from core.prompt_store import FetchedPrompt

MAX_PROBLEMS = 20
MAX_TEXT = 400

# In the output schema as a JSON-schema pattern (supported in strict mode), so the model cannot
# emit a bad target and one bad item cannot fail the whole review.
TARGET_PATTERN = r"^(?:summary|angle|answer|K\d+|C\d+|caveat \d+)$"
_CLOSING_TAG = re.compile(r"</(\s*(?:claim|claims|draft|quote|source|item))", re.IGNORECASE)


class ReflectorProblem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    criterion: Literal["M2", "M3", "M4", "M5"]
    target: str = Field(pattern=TARGET_PATTERN)
    # No maxLength in the schema (a long answer must not fail the call): too-long text is
    # truncated to MAX_TEXT by the validator below.
    problem: str
    fix: str

    @field_validator("problem", "fix")
    @classmethod
    def _clean(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("text must not be empty")
        return value[:MAX_TEXT]


class ReflectOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    problems: list[ReflectorProblem] = Field(max_length=MAX_PROBLEMS)


def _needs_the_locked_answer_changed(
    problem: ReflectorProblem, answer_fact_ids: Collection[str]
) -> bool:
    """Whether fixing ``problem`` would mean rewording the answer, or dropping or rewording a fact
    it rests on. A missing credit (M5) on such a fact is fixable: naming the source changes
    neither the fact's own words nor whether it is in the brief."""
    if problem.target == "answer":
        return True
    return problem.target in answer_fact_ids and problem.criterion != "M5"


def set_aside_problems_with_locked_answer(
    problems: Sequence[ReflectorProblem], answer_fact_ids: Collection[str]
) -> tuple[list[ReflectorProblem], list[ReflectorProblem]]:
    """``(problems a revision can fix, problems set aside)``. The ones set aside are about the
    locked answer or its facts, so they must not start a revision or keep one going."""
    fixable: list[ReflectorProblem] = []
    set_aside: list[ReflectorProblem] = []
    for problem in problems:
        is_locked = _needs_the_locked_answer_changed(problem, answer_fact_ids)
        (set_aside if is_locked else fixable).append(problem)
    return fixable, set_aside


def _system_prompt(prompt: FetchedPrompt) -> str:
    rules = "\n".join(
        f"- {item.id} ({item.name}): fails when {item.fails_when}." for item in reviewer_criteria()
    )
    return prompt.text.replace("{{criteria}}", rules)


def _text(value: str) -> str:
    return _CLOSING_TAG.sub(r"<\\/\1", value)


def _attrs(attrs: dict[str, str]) -> str:
    return " ".join(f'{key}="{escape(value)}"' for key, value in attrs.items())


def _cited_element(label: str, text: str, claim_ids: list[str], claims: dict[str, Claim]) -> str:
    lines = [f"<item {_attrs({'id': label})}>", _text(text)]
    for claim_id in claim_ids:
        found = claims.get(claim_id)
        body = _text(found.text) if found else "(unknown claim)"
        lines.append(f"cites {escape(claim_id)}: {body}")
    lines.append("</item>")
    return "\n".join(lines)


def _claim_element(claim: Claim, sources: dict[str, SourceDoc]) -> str:
    head = _attrs(
        {
            "id": claim.id,
            "disputed": "true" if claim.disputed else "false",
            "support": claim.support,
            "hook_potential": "true" if claim.hook_potential else "false",
        }
    )
    quotes = [
        f"<quote {_attrs({'source_id': quote.source_id})}>{_text(quote.text)}</quote>"
        for quote in claim.quotes
    ]
    listed: list[str] = []
    for source_id in claim.source_ids:
        source = sources.get(source_id)
        listed.append(
            "<source "
            + _attrs(
                {
                    "source_id": source_id,
                    "source_title": source.title if source else "unknown",
                    "source_publisher": source.publisher if source else "unknown",
                    "source_author": source.author if source and source.author else "unknown",
                }
            )
            + "/>"
        )
    body = "\n".join([_text(claim.text), *quotes, *listed])
    return f"<claim {head}>\n{body}\n</claim>"


def _optional_cited_element(label: str, cited: Cited | None, claims: dict[str, Claim]) -> list[str]:
    """The item for a part only some briefs have (an old brief's angle, a new brief's answer)."""
    if cited is None:
        return []
    return [_cited_element(label, cited.text, cited.claim_ids, claims)]


def _user_message(brief: Brief, sources: dict[str, SourceDoc]) -> str:
    claims = {claim.id: claim for claim in brief.claims}
    items = [
        _cited_element("summary", brief.summary.text, brief.summary.claim_ids, claims),
        *_optional_cited_element("angle", brief.angle, claims),
        *_optional_cited_element("answer", brief.answer, claims),
        *(_cited_element(kp.id, kp.text, kp.claim_ids, claims) for kp in brief.key_points),
        *(
            _cited_element(f"caveat {i}", caveat.text, caveat.claim_ids, claims)
            for i, caveat in enumerate(brief.caveats, start=1)
        ),
    ]
    elements = "\n".join(_claim_element(claim, sources) for claim in brief.claims)
    return "<draft>\n" + "\n".join(items) + f"\n</draft>\n<claims>\n{elements}\n</claims>"


def reflect(
    brief: Brief, *, sources: list[SourceDoc], llm: StructuredLLM, prompt: FetchedPrompt
) -> list[ReflectorProblem]:
    """Review ``brief``; ``prompt`` is the fetched ``simone/reflect`` text."""
    source_by_id = {source.id: source for source in sources}
    output = llm.structured(
        "reflect",
        system=_system_prompt(prompt),
        user=_user_message(brief, source_by_id),
        schema=ReflectOutput,
    )
    return output.problems
