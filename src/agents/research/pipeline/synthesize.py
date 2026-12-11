"""Stage 6, Synthesize: one LLM call picks claims and writes cited text; code builds the Brief.

The model never sees page text or quotes and never writes quotes, source ids, support,
disputed or hook_potential: code fills those from the cross-checked claims. The model only
names hook candidates; contradiction caveats are written by code.

It is given the question the brief answers and writes ``answer``, one plain sentence citing its
facts, in place of the old ``angle`` (ADR 0040). The question and who asked it are copied onto
the Brief by code.
"""

import re
from dataclasses import dataclass
from datetime import datetime
from html import escape
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from agents.research.pipeline.angle import AngleQuestion
from agents.research.pipeline.cross_check import Contradiction, CrossCheckResult, MergedClaim
from agents.research.pipeline.llm_protocol import StructuredLLM
from agents.research.pipeline.prompts import load_prompt
from agents.research.pipeline.quotes import normalise
from agents.research.pipeline.schemas import Brief, Cited, Claim, KeyPoint, Source
from agents.research.pipeline.search_stage import SourceDoc
from agents.research.pipeline.untrusted import question_block
from core.prompt_store import FetchedPrompt

MIN_CLAIMS = 8
MAX_CLAIMS = 15
MAX_HOOKS = 3
MAX_CAVEATS = 6

_CLOSING_TAG = re.compile(r"</(\s*claim)", re.IGNORECASE)
_FEEDBACK_CLOSING_TAG = re.compile(
    r"</(\s*(?:previous_draft|problems|problem|claim_ids|hooks|summary|angle|answer|key_point"
    r"|caveat))",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Revision:
    """What a revision starts from: the previous draft and every problem found in it."""

    draft: Brief
    problems: list[str]


class SynthesisError(Exception):
    """Too few chosen claims resolve to verified ones, so no Brief can be built."""

    def __init__(self, message: str = "synthesize: fewer than 8 usable claims") -> None:
        self.message = message
        super().__init__(message)

    def error_detail(self) -> str:
        return self.message


def _non_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("text must not be empty")
    return value


class CitedOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    claim_ids: list[str] = Field(min_length=1)

    _check_text = field_validator("text")(_non_blank)


_TRAILING = " \t\r\n.,;:!?"
_GENERIC_SOURCE = re.compile(
    r"^(?:the\s+)?(?:(?:some|many|several|recent|new|other|one|a|an)\s+)?"
    r"(?:stud(?:y|ies)|experts?|researchers?|scientists?|analysts?|reports?|sources?|critics?|"
    r"psychologists?|academics?|scholars?|authors?|(?:scientific\s+)?research|unknown)"
    r"(?:\s+(?:show|shows|say|says|suggest|suggests|find|finds|found|claim|claims))?$"
)


# Words that start ordinary sentences. Only these are lowercased after "According to X, ":
# a first word that is not on the list may be a name ("Google", "Pixel Tag", "Nature"), and a
# capital letter mid-sentence reads better than a lowercased name.
_COMMON_FIRST_WORDS = frozenset(
    [
        "a",
        "an",
        "the",
        "this",
        "that",
        "these",
        "those",
        "some",
        "most",
        "many",
        "much",
        "more",
        "less",
        "few",
        "several",
        "all",
        "any",
        "each",
        "every",
        "no",
        "none",
        "both",
        "either",
        "neither",
        "one",
        "two",
        "three",
        "it",
        "its",
        "they",
        "their",
        "there",
        "here",
        "we",
        "our",
        "you",
        "your",
        "he",
        "she",
        "his",
        "her",
        "people",
        "researchers",
        "scientists",
        "experts",
        "studies",
        "research",
        "evidence",
        "data",
        "in",
        "on",
        "at",
        "by",
        "for",
        "from",
        "with",
        "without",
        "about",
        "around",
        "after",
        "before",
        "during",
        "while",
        "when",
        "where",
        "if",
        "although",
        "though",
        "because",
        "since",
        "unlike",
        "like",
        "as",
        "to",
        "of",
        "and",
        "but",
        "or",
        "so",
        "yet",
        "not",
        "only",
    ]
)


def lower_first(text: str) -> str:
    """Lowercase the first character only when the first word is a common sentence starter.

    Anything else is kept as is, so names ("Google", "Pixel Tag", "Nature"), acronyms ("MRI"),
    mixed-case names ("iPhone") and "I" are never lowercased.
    """
    if not text:
        return text
    first_word = text.split()[0].rstrip(_TRAILING + "'\"").lower()
    if first_word not in _COMMON_FIRST_WORDS:
        return text
    return text[0].lower() + text[1:]


class Attribution(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim_id: str
    source_name: str

    @field_validator("source_name")
    @classmethod
    def _check_source_name(cls, value: str) -> str:
        name = value.strip().rstrip(_TRAILING).strip()
        if not name:
            raise ValueError("source_name must not be empty")
        if _GENERIC_SOURCE.match(name.lower()):
            raise ValueError("source_name must be a specific named source, not a generic one")
        return name


class SynthOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Counts are strict-mode compatible; uniqueness and blank text are enforced by validators.
    claim_ids: list[str] = Field(min_length=MIN_CLAIMS, max_length=MAX_CLAIMS)
    summary: CitedOut
    answer: CitedOut
    key_points: list[CitedOut] = Field(min_length=5, max_length=8)
    caveats: list[CitedOut] = Field(max_length=MAX_CAVEATS)
    attributions: list[Attribution]
    hook_claim_ids: list[str] = Field(max_length=MAX_HOOKS)

    @field_validator("claim_ids")
    @classmethod
    def _check_unique(cls, ids: list[str]) -> list[str]:
        if len(set(ids)) != len(ids):
            raise ValueError("claim_ids must be unique")
        return ids

    @field_validator("hook_claim_ids")
    @classmethod
    def _check_hooks_unique(cls, ids: list[str]) -> list[str]:
        if len(set(ids)) != len(ids):
            raise ValueError("hook_claim_ids must be unique")
        return ids


def _attrs(attrs: dict[str, str]) -> str:
    return " ".join(f'{key}="{escape(value)}"' for key, value in attrs.items())


def _source_element(source_id: str, source: SourceDoc | None) -> str:
    return (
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


def _conflicts_with(claim_id: str, contradictions: list[Contradiction]) -> list[str]:
    """Ids of the other claims that contradict this one, in first-seen order."""
    found: dict[str, None] = {}
    for contradiction in contradictions:
        if claim_id in contradiction.claim_ids:
            found.update((cid, None) for cid in contradiction.claim_ids if cid != claim_id)
    return list(found)


def _claim_element(
    claim: MergedClaim, sources: dict[str, SourceDoc], contradictions: list[Contradiction]
) -> str:
    text = _CLOSING_TAG.sub(r"<\\/\1", claim.text)
    attrs = {
        "id": claim.id,
        "support": claim.support,
        "disputed": "true" if claim.disputed else "false",
    }
    conflicts = _conflicts_with(claim.id, contradictions)
    if conflicts:
        attrs["conflicts_with"] = " ".join(conflicts)
    head = _attrs(attrs)
    listed = "\n".join(_source_element(sid, sources.get(sid)) for sid in claim.source_ids)
    return f"<claim {head}>\n{text}\n{listed}\n</claim>"


def _user_message(
    topic: str,
    question: AngleQuestion,
    researched_at: datetime,
    merged: list[MergedClaim],
    sources: dict[str, SourceDoc],
    contradictions: list[Contradiction],
) -> str:
    elements = "\n".join(_claim_element(c, sources, contradictions) for c in merged)
    return (
        f"<topic>{topic}</topic>\n"
        f"{question_block(question.text)}\n"
        f"<today>{researched_at.date().isoformat()}</today>\n"
        f"<claims>\n{elements}\n</claims>"
    )


def _feedback_text(value: str) -> str:
    return _FEEDBACK_CLOSING_TAG.sub(r"<\\/\1", value)


def _optional_cited_element(tag: str, cited: Cited | None) -> list[str]:
    """``<tag cites="..">text</tag>`` for a part of the draft that may be missing (an old
    brief's angle, or a new brief's answer); nothing when the draft has none."""
    if cited is None:
        return []
    claim_ids = escape(", ".join(cited.claim_ids))
    return [f'<{tag} cites="{claim_ids}">{_feedback_text(cited.text)}</{tag}>']


def _feedback_message(feedback: Revision, contradictions: list[Contradiction]) -> str:
    draft = feedback.draft
    # Code re-adds contradiction caveats on every draft, so only the model's own are shown.
    # They keep their number in the Brief ("caveat <n>"), which is what the reflector targets.
    code_written = {normalise(c.explanation) for c in contradictions}

    def cites(ids: list[str]) -> str:
        return escape(", ".join(ids))

    hooks = [claim.id for claim in draft.claims if claim.hook_potential]
    lines = [
        "<previous_draft>",
        f"<claim_ids>{cites([claim.id for claim in draft.claims])}</claim_ids>",
        f"<hooks>{cites(hooks)}</hooks>",
        f'<summary cites="{cites(draft.summary.claim_ids)}">'
        f"{_feedback_text(draft.summary.text)}</summary>",
        *_optional_cited_element("angle", draft.angle),
        *_optional_cited_element("answer", draft.answer),
        *(
            f'<key_point id="{kp.id}" cites="{cites(kp.claim_ids)}">'
            f"{_feedback_text(kp.text)}</key_point>"
            for kp in draft.key_points
        ),
        *(
            f'<caveat id="caveat {i}" cites="{cites(caveat.claim_ids)}">'
            f"{_feedback_text(caveat.text)}</caveat>"
            for i, caveat in enumerate(draft.caveats, start=1)
            if normalise(caveat.text) not in code_written
        ),
        "</previous_draft>",
        "<problems>",
        *(f"<problem>{_feedback_text(problem)}</problem>" for problem in feedback.problems),
        "</problems>",
    ]
    return "\n".join(lines)


def synthesize(
    topic: str,
    topic_type: Literal["evergreen", "current"],
    researched_at: datetime,
    cross: CrossCheckResult,
    sources: list[SourceDoc],
    llm: StructuredLLM,
    feedback: Revision | None = None,
    revise_prompt: FetchedPrompt | None = None,
    *,
    question: AngleQuestion,
) -> Brief:
    """Write a Brief that answers ``question``; with ``feedback``, revise it using
    ``revise_prompt`` (``simone/revise``)."""
    source_by_id = {source.id: source for source in sources}
    system = load_prompt("synthesize")
    user = _user_message(
        topic, question, researched_at, cross.claims, source_by_id, cross.contradictions
    )
    if feedback is not None:
        if revise_prompt is None:
            raise ValueError("synthesize: feedback needs the revise prompt")
        system = f"{system}\n\n{revise_prompt.text}"
        user = f"{user}\n{_feedback_message(feedback, cross.contradictions)}"
    output = llm.structured("synthesize", system=system, user=user, schema=SynthOutput)
    merged_by_id = {c.id: c for c in cross.claims}
    source_names: dict[str, str] = {}
    for attribution in output.attributions:
        source_names.setdefault(attribution.claim_id, attribution.source_name)
    hooks = set(output.hook_claim_ids)

    # An unknown id is skipped here but left in summary/key_points/caveats, so Validate (M1)
    # flags the dangling reference.
    claims: list[Claim] = []
    for claim_id in output.claim_ids:
        merged = merged_by_id.get(claim_id)
        if merged is None or any(sid not in source_by_id for sid in merged.source_ids):
            continue
        text = merged.text
        name = source_names.get(claim_id)
        if merged.disputed and name:
            text = f"According to {name}, {lower_first(merged.text)}"
        claims.append(
            Claim(
                id=merged.id,
                text=text,
                quotes=merged.quotes,
                source_ids=merged.source_ids,
                support=merged.support,
                disputed=merged.disputed,
                hook_potential=(
                    merged.id in hooks and merged.support == "corroborated" and not merged.disputed
                ),
            )
        )
    if len(claims) < MIN_CLAIMS:
        raise SynthesisError()

    # Contradiction caveats are written by code, and only when every claim in the contradiction
    # is in the brief, so a caveat never cites a claim the brief does not have.
    chosen = {claim.id for claim in claims}
    contradiction_caveats = [
        Cited(
            text=contradiction.explanation, claim_ids=list(dict.fromkeys(contradiction.claim_ids))
        )
        for contradiction in cross.contradictions
        if all(cid in chosen for cid in contradiction.claim_ids)
    ]
    caveats: list[Cited] = []
    seen_caveats: set[str] = set()
    for caveat in [
        *contradiction_caveats,
        *(Cited(text=c.text, claim_ids=c.claim_ids) for c in output.caveats),
    ]:
        key = normalise(caveat.text)
        if key not in seen_caveats:
            seen_caveats.add(key)
            caveats.append(caveat)
    caveats = caveats[:MAX_CAVEATS]

    cited_ids = list(dict.fromkeys(sid for claim in claims for sid in claim.source_ids))
    brief_sources = [
        Source(
            id=s.id,
            title=s.title,
            url=s.url,
            publisher=s.publisher,
            author=s.author,
            published_date=s.published_date,
        )
        for s in (source_by_id[sid] for sid in cited_ids)
    ]
    return Brief(
        topic=topic,
        topic_type=topic_type,
        researched_at=researched_at,
        summary=Cited(text=output.summary.text, claim_ids=output.summary.claim_ids),
        angle=None,
        claims=claims,
        key_points=[
            KeyPoint(id=f"K{i}", text=kp.text, claim_ids=kp.claim_ids)
            for i, kp in enumerate(output.key_points, start=1)
        ],
        caveats=caveats,
        sources=brief_sources,
        angle_question=question.text,
        angle_source=question.source,
        answer=Cited(text=output.answer.text, claim_ids=output.answer.claim_ids),
    )
