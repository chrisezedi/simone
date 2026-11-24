"""Stage 6, Synthesize: one LLM call picks claims and writes cited text; code builds the Brief.

The model never sees page text or quotes and never writes quotes, source ids, support,
disputed or hook_potential: code fills those from the verified claims.
"""

import re
from datetime import datetime
from html import escape
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from simone.pipeline.extract import IdentifiedCandidate
from simone.pipeline.llm_protocol import StructuredLLM
from simone.pipeline.prompts import load_prompt
from simone.pipeline.schemas import Brief, Cited, Claim, KeyPoint, Quote, Source
from simone.pipeline.search_stage import SourceDoc

MIN_CLAIMS = 8
MAX_CLAIMS = 15

_CLOSING_TAG = re.compile(r"</(\s*claim)", re.IGNORECASE)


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


def lower_first(text: str) -> str:
    """Lowercase only the first character, unless it starts an acronym or mixed-case name.

    Kept as is when the first word is all caps with 2+ letters ("MRI"), is "I", or has an
    uppercase second character ("iPhone", "eBay"). A leading proper noun ("Nature") is still
    lowercased: the heuristic cannot know it.
    """
    if not text:
        return text
    first_word = text.split()[0].rstrip(_TRAILING + "'\"")
    letters = [ch for ch in first_word if ch.isalpha()]
    if len(letters) >= 2 and all(ch.isupper() for ch in letters):
        return text
    if first_word == "I" or first_word.startswith("I'"):
        return text
    if len(text) > 1 and text[1].isupper():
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
    angle: CitedOut
    key_points: list[CitedOut] = Field(min_length=5, max_length=8)
    caveats: list[CitedOut] = Field(max_length=6)
    attributions: list[Attribution]

    @field_validator("claim_ids")
    @classmethod
    def _check_unique(cls, ids: list[str]) -> list[str]:
        if len(set(ids)) != len(ids):
            raise ValueError("claim_ids must be unique")
        return ids


def _claim_element(claim: IdentifiedCandidate, source: SourceDoc | None) -> str:
    text = _CLOSING_TAG.sub(r"<\\/\1", claim.text)
    attrs = {
        "id": claim.id,
        "hedged": "true" if claim.hedged else "false",
        "source_id": claim.source_id,
        "source_title": source.title if source else "unknown",
        "source_publisher": source.publisher if source else "unknown",
        "source_author": (source.author if source and source.author else "unknown"),
    }
    rendered = " ".join(f'{key}="{escape(value)}"' for key, value in attrs.items())
    return f"<claim {rendered}>{text}</claim>"


def _user_message(
    topic: str,
    researched_at: datetime,
    verified: list[IdentifiedCandidate],
    sources: dict[str, SourceDoc],
) -> str:
    elements = "\n".join(_claim_element(c, sources.get(c.source_id)) for c in verified)
    return (
        f"<topic>{topic}</topic>\n"
        f"<today>{researched_at.date().isoformat()}</today>\n"
        f"<claims>\n{elements}\n</claims>"
    )


def synthesize(
    topic: str,
    topic_type: Literal["evergreen", "current"],
    researched_at: datetime,
    verified: list[IdentifiedCandidate],
    sources: list[SourceDoc],
    llm: StructuredLLM,
) -> Brief:
    source_by_id = {source.id: source for source in sources}
    output = llm.structured(
        "synthesize",
        system=load_prompt("synthesize"),
        user=_user_message(topic, researched_at, verified, source_by_id),
        schema=SynthOutput,
    )
    verified_by_id = {c.id: c for c in verified}
    source_names: dict[str, str] = {}
    for attribution in output.attributions:
        source_names.setdefault(attribution.claim_id, attribution.source_name)

    # An unknown id is skipped here but left in summary/key_points/caveats, so Validate (M1)
    # flags the dangling reference.
    claims: list[Claim] = []
    for claim_id in output.claim_ids:
        candidate = verified_by_id.get(claim_id)
        if candidate is None or candidate.source_id not in source_by_id:
            continue
        text = candidate.text
        name = source_names.get(claim_id)
        if candidate.hedged and name:
            text = f"According to {name}, {lower_first(candidate.text)}"
        claims.append(
            Claim(
                id=candidate.id,
                text=text,
                quotes=[Quote(source_id=candidate.source_id, text=candidate.quote)],
                source_ids=[candidate.source_id],
                support="single_source",
                disputed=candidate.hedged,
                hook_potential=False,  # feature-1 temporary scope
            )
        )
    if len(claims) < MIN_CLAIMS:
        raise SynthesisError()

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
        angle=Cited(text=output.angle.text, claim_ids=output.angle.claim_ids),
        claims=claims,
        key_points=[
            KeyPoint(id=f"K{i}", text=kp.text, claim_ids=kp.claim_ids)
            for i, kp in enumerate(output.key_points, start=1)
        ],
        caveats=[Cited(text=c.text, claim_ids=c.claim_ids) for c in output.caveats],
        sources=brief_sources,
    )
