"""Synthesize: one LLM call picks claims and writes cited text; code builds the Brief.

The model never sees page text or quotes and never writes quotes, source ids, support,
disputed or hook_potential: code fills those from the cross-checked claims. The model only
names hook candidates; contradiction caveats are written by code.

The brief is built around one main answer, which is locked before this stage: the model sees it and
gives every chosen fact a job for it, but never writes it. Code copies the sentence, its fact ids
and the question onto the Brief, puts back any of the answer's facts the model left out, and makes
sure a fact that challenges the answer has a caveat.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from html import escape
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from agents.research.pipeline.angle import AngleQuestion
from agents.research.pipeline.cross_check import Contradiction, CrossCheckResult, MergedClaim
from agents.research.pipeline.llm_protocol import StructuredLLM
from agents.research.pipeline.main_answer import LockedMainAnswer
from agents.research.pipeline.prompts import load_prompt
from agents.research.pipeline.quotes import normalise
from agents.research.pipeline.schemas import Brief, Cited, Claim, FactJob, KeyPoint, Source
from agents.research.pipeline.search_stage import SourceDoc
from agents.research.pipeline.untrusted import main_answer_block, question_block
from core.prompt_store import FetchedPrompt

MIN_CLAIMS = 8
MAX_CLAIMS = 15
MAX_HOOKS = 3
MAX_CAVEATS = 6
# The job of a fact the answer rests on when the model gave it none, or one it cannot have.
JOB_OF_ANSWER_FACT: FactJob = "proves"
CHALLENGE_CAVEAT_PREFIX = "This challenges the main answer: "

_CLOSING_TAG = re.compile(r"</(\s*claim)", re.IGNORECASE)
_FEEDBACK_CLOSING_TAG = re.compile(
    r"</(\s*(?:previous_draft|problems|problem|facts|hooks|summary|angle|key_point|caveat))",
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


class ChosenFact(BaseModel):
    """A fact the model chose for the brief, and what it does for the main answer."""

    model_config = ConfigDict(extra="forbid")

    claim_id: str
    job: FactJob


class SynthOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Counts are strict-mode compatible; uniqueness and blank text are enforced by validators.
    facts: list[ChosenFact] = Field(min_length=MIN_CLAIMS, max_length=MAX_CLAIMS)
    summary: CitedOut
    key_points: list[CitedOut] = Field(min_length=5, max_length=8)
    caveats: list[CitedOut] = Field(max_length=MAX_CAVEATS)
    attributions: list[Attribution]
    hook_claim_ids: list[str] = Field(max_length=MAX_HOOKS)

    @field_validator("facts")
    @classmethod
    def _check_facts_unique(cls, facts: list[ChosenFact]) -> list[ChosenFact]:
        if len({fact.claim_id for fact in facts}) != len(facts):
            raise ValueError("facts must be different claims")
        return facts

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
    locked_answer: LockedMainAnswer,
    researched_at: datetime,
    merged: list[MergedClaim],
    sources: dict[str, SourceDoc],
    contradictions: list[Contradiction],
) -> str:
    elements = "\n".join(_claim_element(c, sources, contradictions) for c in merged)
    return (
        f"<topic>{topic}</topic>\n"
        f"{question_block(question.text)}\n"
        f"{main_answer_block(locked_answer.text, locked_answer.claim_ids)}\n"
        f"<today>{researched_at.date().isoformat()}</today>\n"
        f"<claims>\n{elements}\n</claims>"
    )


def _feedback_text(value: str) -> str:
    return _FEEDBACK_CLOSING_TAG.sub(r"<\\/\1", value)


def _optional_cited_element(tag: str, cited: Cited | None) -> list[str]:
    """``<tag cites="..">text</tag>`` for a part of the draft that may be missing (an old
    brief's angle); nothing when the draft has none."""
    if cited is None:
        return []
    claim_ids = escape(", ".join(cited.claim_ids))
    return [f'<{tag} cites="{claim_ids}">{_feedback_text(cited.text)}</{tag}>']


def _feedback_message(feedback: Revision, contradictions: list[Contradiction]) -> str:
    draft = feedback.draft
    # Contradiction caveats are left out, because code adds them again to every draft. The model's
    # own caveats are shown, and so are the ones code wrote for facts that challenge the answer.
    # Each keeps its number in the Brief ("caveat <n>"), which is what the reflector targets.
    contradiction_caveats = {normalise(c.explanation) for c in contradictions}

    def cites(ids: list[str]) -> str:
        return escape(", ".join(ids))

    # The answer is not shown as part of the draft: it is locked, and the message already has it.
    hooks = [claim.id for claim in draft.claims if claim.hook_potential]
    lines = [
        "<previous_draft>",
        "<facts>",
        *(
            f'<fact claim_id="{escape(claim.id)}" job="{claim.job or ""}"/>'
            for claim in draft.claims
        ),
        "</facts>",
        f"<hooks>{cites(hooks)}</hooks>",
        f'<summary cites="{cites(draft.summary.claim_ids)}">'
        f"{_feedback_text(draft.summary.text)}</summary>",
        *_optional_cited_element("angle", draft.angle),
        *(
            f'<key_point id="{kp.id}" cites="{cites(kp.claim_ids)}">'
            f"{_feedback_text(kp.text)}</key_point>"
            for kp in draft.key_points
        ),
        *(
            f'<caveat id="caveat {i}" cites="{cites(caveat.claim_ids)}">'
            f"{_feedback_text(caveat.text)}</caveat>"
            for i, caveat in enumerate(draft.caveats, start=1)
            if normalise(caveat.text) not in contradiction_caveats
        ),
        "</previous_draft>",
        "<problems>",
        *(f"<problem>{_feedback_text(problem)}</problem>" for problem in feedback.problems),
        "</problems>",
    ]
    return "\n".join(lines)


def _cited_claim_ids(output: SynthOutput) -> set[str]:
    """Every claim id the model's own texts cite."""
    cited = [output.summary, *output.key_points, *output.caveats]
    return {claim_id for text in cited for claim_id in text.claim_ids}


def _drop_facts_over_the_limit(
    facts: list[ChosenFact], answer_ids: Sequence[str], cited_ids: set[str]
) -> list[ChosenFact]:
    """At most ``MAX_CLAIMS`` facts. The last fact that no text cites goes first. A fact that
    challenges the answer goes only when nothing else can, and the answer's own facts never do."""

    def reasons_to_keep(fact: ChosenFact) -> tuple[bool, bool, int]:
        """Sorts the fact with the weakest reasons first; the strongest reason is compared first.
        Between equals, the model's order counts: the earlier fact is worth more."""
        challenges_the_answer = fact.job == "challenges"
        is_cited = fact.claim_id in cited_ids
        return (challenges_the_answer, is_cited, -facts.index(fact))

    can_go = [fact for fact in facts if fact.claim_id not in answer_ids]
    too_many = max(0, len(facts) - MAX_CLAIMS)
    going = {fact.claim_id for fact in sorted(can_go, key=reasons_to_keep)[:too_many]}
    return [fact for fact in facts if fact.claim_id not in going]


def _add_missing_answer_facts(
    chosen: list[ChosenFact], answer_ids: Sequence[str]
) -> list[ChosenFact]:
    """The model's chosen facts, after any fact the answer rests on that it left out: those come
    first, as the answer needs them."""
    chosen_ids = {fact.claim_id for fact in chosen}
    left_out = [
        ChosenFact(claim_id=claim_id, job=JOB_OF_ANSWER_FACT)
        for claim_id in answer_ids
        if claim_id not in chosen_ids
    ]
    return [*left_out, *chosen]


def _correct_jobs_of_answer_facts(
    facts: list[ChosenFact], answer_ids: Sequence[str]
) -> list[ChosenFact]:
    """A fact the answer rests on cannot also challenge it, whatever the model said."""
    return [
        ChosenFact(claim_id=fact.claim_id, job=JOB_OF_ANSWER_FACT)
        if fact.claim_id in answer_ids and fact.job == "challenges"
        else fact
        for fact in facts
    ]


def _build_claim(
    merged: MergedClaim, job: FactJob, source_name: str | None, *, is_hook: bool
) -> Claim:
    """The brief's claim: the cross-checked one, word for word, with "According to X, " in front
    when it is disputed and the model named its source."""
    text = merged.text
    if merged.disputed and source_name:
        text = f"According to {source_name}, {lower_first(merged.text)}"
    return Claim(
        id=merged.id,
        text=text,
        quotes=merged.quotes,
        source_ids=merged.source_ids,
        support=merged.support,
        disputed=merged.disputed,
        hook_potential=is_hook and merged.support == "corroborated" and not merged.disputed,
        job=job,
    )


def _build_claims(
    output: SynthOutput,
    locked_answer: LockedMainAnswer,
    merged_by_id: dict[str, MergedClaim],
    source_by_id: dict[str, SourceDoc],
) -> list[Claim]:
    """The brief's claims, in order. Raises ``SynthesisError`` when too few are usable."""
    # An unknown id is skipped here but left in summary/key_points/caveats, so Validate (M1)
    # flags the dangling reference.
    usable = [
        fact
        for fact in output.facts
        if fact.claim_id in merged_by_id
        and all(sid in source_by_id for sid in merged_by_id[fact.claim_id].source_ids)
    ]
    answer_ids = locked_answer.claim_ids
    facts = _correct_jobs_of_answer_facts(_add_missing_answer_facts(usable, answer_ids), answer_ids)
    facts = _drop_facts_over_the_limit(facts, answer_ids, _cited_claim_ids(output))
    if len(facts) < MIN_CLAIMS:
        raise SynthesisError()
    source_names: dict[str, str] = {}
    for attribution in output.attributions:
        source_names.setdefault(attribution.claim_id, attribution.source_name)
    return [
        _build_claim(
            merged_by_id[fact.claim_id],
            fact.job,
            source_names.get(fact.claim_id),
            is_hook=fact.claim_id in output.hook_claim_ids,
        )
        for fact in facts
    ]


def _without_repeats(caveats: Sequence[Cited]) -> list[Cited]:
    first_with_text: dict[str, Cited] = {}
    for caveat in caveats:
        first_with_text.setdefault(normalise(caveat.text), caveat)
    return list(first_with_text.values())


def _build_caveats(
    written: Sequence[CitedOut], contradictions: Sequence[Contradiction], claims: Sequence[Claim]
) -> list[Cited]:
    """The contradictions' caveats (written by code), then the model's, at most ``MAX_CAVEATS``.
    Then one for each fact that challenges the answer and that no caveat cites yet: these are
    never capped, because the script must know every limit on the answer."""
    # Only when every claim in the contradiction is in the brief, so a caveat never cites a claim
    # the brief does not have.
    chosen = {claim.id for claim in claims}
    contradiction_caveats = [
        Cited(
            text=contradiction.explanation, claim_ids=list(dict.fromkeys(contradiction.claim_ids))
        )
        for contradiction in contradictions
        if chosen.issuperset(contradiction.claim_ids)
    ]
    models_caveats = [Cited(text=c.text, claim_ids=c.claim_ids) for c in written]
    caveats = _without_repeats([*contradiction_caveats, *models_caveats])[:MAX_CAVEATS]
    with_caveat = {claim_id for caveat in caveats for claim_id in caveat.claim_ids}
    return caveats + [
        Cited(text=f"{CHALLENGE_CAVEAT_PREFIX}{claim.text}", claim_ids=[claim.id])
        for claim in claims
        if claim.job == "challenges" and claim.id not in with_caveat
    ]


def _build_sources(claims: Sequence[Claim], source_by_id: dict[str, SourceDoc]) -> list[Source]:
    """The sources the claims cite, in the order they are first cited, without page text."""
    cited_ids = dict.fromkeys(sid for claim in claims for sid in claim.source_ids)
    return [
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
    locked_answer: LockedMainAnswer,
) -> Brief:
    """Write a Brief built around ``locked_answer``, which answers ``question``; with ``feedback``,
    revise it using ``revise_prompt`` (``simone/revise_for_main_answer``)."""
    source_by_id = {source.id: source for source in sources}
    system = load_prompt("synthesize")
    user = _user_message(
        topic,
        question,
        locked_answer,
        researched_at,
        cross.claims,
        source_by_id,
        cross.contradictions,
    )
    if feedback is not None:
        if revise_prompt is None:
            raise ValueError("synthesize: feedback needs the revise prompt")
        system = f"{system}\n\n{revise_prompt.text}"
        user = f"{user}\n{_feedback_message(feedback, cross.contradictions)}"
    output = llm.structured("synthesize", system=system, user=user, schema=SynthOutput)
    claims = _build_claims(output, locked_answer, {c.id: c for c in cross.claims}, source_by_id)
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
        caveats=_build_caveats(output.caveats, cross.contradictions, claims),
        sources=_build_sources(claims, source_by_id),
        angle_question=question.text,
        angle_source=question.source,
        answer=Cited(text=locked_answer.text, claim_ids=list(locked_answer.claim_ids)),
        answer_is_checked=locked_answer.is_checked,
    )
