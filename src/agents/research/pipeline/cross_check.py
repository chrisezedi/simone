"""Stage 5, Cross-check: one LLM call finds duplicate claims; code applies it.

The model sees claim text and source details only (never page text or quotes) and returns ids.
It never writes claim text: a merged claim takes the canonical member's own text, and code
builds quotes, source ids, support and disputed. Model mistakes are cleaned up, never trusted.

The facts the main answer rests on are protected: whatever the model picks, such a fact keeps its
own id and text in a merge.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from html import escape
from typing import Literal

from pydantic import BaseModel, ConfigDict

from agents.research.pipeline.extract import IdentifiedCandidate
from agents.research.pipeline.llm_protocol import StructuredLLM
from agents.research.pipeline.origins import origin_map, origin_seed
from agents.research.pipeline.schemas import Quote
from agents.research.pipeline.search_stage import SourceDoc
from core.prompt_store import FetchedPrompt

_CLOSING_TAG = re.compile(r"</(\s*claim)", re.IGNORECASE)


class SourceGroupOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_ids: list[str]
    reason: str


class ClaimGroupOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim_ids: list[str]
    canonical_claim_id: str


class ContradictionOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim_ids: list[str]
    explanation: str


class CrossCheckOutput(BaseModel):
    # No size or uniqueness constraints: strict structured output does not support them, and
    # code sanitises the lists instead.
    model_config = ConfigDict(extra="forbid")

    source_groups: list[SourceGroupOut]
    claim_groups: list[ClaimGroupOut]
    contradictions: list[ContradictionOut]


@dataclass(frozen=True)
class MergedClaim:
    id: str
    text: str
    quotes: list[Quote]
    source_ids: list[str]
    support: Literal["corroborated", "single_source"]
    disputed: bool


@dataclass(frozen=True)
class Contradiction:
    claim_ids: list[str]
    explanation: str


@dataclass(frozen=True)
class CrossCheckResult:
    claims: list[MergedClaim]
    origin_of: dict[str, str]
    contradictions: list[Contradiction]
    # Counts after clean-up, for the trace only.
    source_group_count: int = 0
    claim_group_count: int = 0
    # Every fact's id -> the id of the fact it ended up in (its own when it was not merged).
    merged_into: dict[str, str] = field(default_factory=dict)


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
    topic: str, claims: list[IdentifiedCandidate], sources: dict[str, SourceDoc]
) -> str:
    elements = "\n".join(_claim_element(c, sources.get(c.source_id)) for c in claims)
    return f"<topic>{topic}</topic>\n<claims>\n{elements}\n</claims>"


def _canonical_member(members: list[str], models_pick: str, protected_ids: Sequence[str]) -> str:
    """The member whose id and text a merged claim keeps: the first protected one, else the
    model's pick, else (when that is not a member) the first."""
    for protected_id in protected_ids:
        if protected_id in members:
            return protected_id
    return models_pick if models_pick in members else members[0]


def _valid_groups(
    output: CrossCheckOutput,
    by_id: dict[str, IdentifiedCandidate],
    protected_ids: Sequence[str],
) -> list[tuple[list[str], str]]:
    """Clean claim groups: (member ids in the model's order, canonical id)."""
    taken: set[str] = set()
    groups: list[tuple[list[str], str]] = []
    for raw in output.claim_groups:
        members = [cid for cid in dict.fromkeys(raw.claim_ids) if cid in by_id and cid not in taken]
        if len(members) < 2:
            continue
        taken.update(members)
        canonical = _canonical_member(members, raw.canonical_claim_id, protected_ids)
        groups.append((members, canonical))
    return groups


def _quotes_and_sources(
    members: list[str], canonical: str, by_id: dict[str, IdentifiedCandidate]
) -> tuple[list[Quote], list[str]]:
    """One quote per source: the canonical member's, else the first member from that source."""
    quote_for: dict[str, str] = {}
    for cid in [canonical, *members]:
        member = by_id[cid]
        quote_for.setdefault(member.source_id, member.quote)
    source_order = list(
        dict.fromkeys([by_id[canonical].source_id, *(by_id[m].source_id for m in members)])
    )
    return [Quote(source_id=sid, text=quote_for[sid]) for sid in source_order], source_order


def cross_check(
    claims: list[IdentifiedCandidate],
    sources: list[SourceDoc],
    topic: str,
    llm: StructuredLLM,
    *,
    prompt: FetchedPrompt,
    protected_ids: Sequence[str] = (),
) -> CrossCheckResult:
    """``prompt`` is the fetched ``simone/cross_check`` text.

    Each of ``protected_ids`` (the main answer's facts, in its order) keeps its id and text when
    it is merged. When two of them merge the first stays; ``merged_into`` says where the other
    went.
    """
    source_by_id = {source.id: source for source in sources}
    output = llm.structured(
        "cross_check",
        system=prompt.text,
        user=_user_message(topic, claims, source_by_id),
        schema=CrossCheckOutput,
    )
    by_id = {c.id: c for c in claims}
    position = {c.id: i for i, c in enumerate(claims)}
    origin_of = origin_map(
        {s.id: origin_seed(s.url) for s in sources}, [g.source_ids for g in output.source_groups]
    )

    groups = _valid_groups(output, by_id, protected_ids)
    merged_id = _merged_claim_ids(claims, groups)
    contradictions, in_conflict = _map_contradictions(output, merged_id)

    # A merged claim sits where its earliest member was, so the original order is kept.
    placed: list[tuple[int, MergedClaim]] = []
    grouped = {cid for members, _ in groups for cid in members}
    for members, canonical in groups:
        merged_claim = _build_merged_claim(members, canonical, by_id, origin_of, in_conflict)
        placed.append((min(position[m] for m in members), merged_claim))
    for claim in claims:
        if claim.id not in grouped:
            merged_claim = _build_merged_claim([claim.id], claim.id, by_id, origin_of, in_conflict)
            placed.append((position[claim.id], merged_claim))
    placed.sort(key=lambda item: item[0])
    source_group_count = sum(
        1
        for g in output.source_groups
        if len({sid for sid in g.source_ids if sid in source_by_id}) >= 2
    )
    return CrossCheckResult(
        [m for _, m in placed],
        origin_of,
        contradictions,
        source_group_count=source_group_count,
        claim_group_count=len(groups),
        merged_into=merged_id,
    )


def _merged_claim_ids(
    claims: list[IdentifiedCandidate], groups: list[tuple[list[str], str]]
) -> dict[str, str]:
    """Every claim id -> the id of the claim it ends up in (itself when it was not merged)."""
    merged_id: dict[str, str] = {}
    for members, canonical in groups:
        for cid in members:
            merged_id[cid] = canonical
    for claim in claims:
        merged_id.setdefault(claim.id, claim.id)
    return merged_id


def _map_contradictions(
    output: CrossCheckOutput, merged_id: dict[str, str]
) -> tuple[list[Contradiction], set[str]]:
    """The contradictions mapped onto merged claim ids, and the ids of the claims in conflict."""
    contradictions: list[Contradiction] = []
    in_conflict: set[str] = set()
    for raw in output.contradictions:
        ids = list(dict.fromkeys(merged_id[c] for c in raw.claim_ids if c in merged_id))
        explanation = raw.explanation.strip()
        if not explanation:
            continue
        if len(ids) == 1 and len({c for c in raw.claim_ids if c in merged_id}) >= 2:
            # Claims that were merged into one disagree with each other: the merged claim is
            # disputed (so it cannot be a hook) rather than losing that information.
            in_conflict.add(ids[0])
            continue
        if len(ids) < 2:
            continue
        contradictions.append(Contradiction(ids, explanation))
        in_conflict.update(ids)
    return contradictions, in_conflict


def _build_merged_claim(
    members: list[str],
    canonical: str,
    by_id: dict[str, IdentifiedCandidate],
    origin_of: dict[str, str],
    in_conflict: set[str],
) -> MergedClaim:
    """One merged claim: the canonical member's text, one quote per source, and whether two
    independent origins back it."""
    quotes, source_ids = _quotes_and_sources(members, canonical, by_id)
    origins = {origin_of.get(sid, sid) for sid in source_ids}
    return MergedClaim(
        id=canonical,
        text=by_id[canonical].text,
        quotes=quotes,
        source_ids=source_ids,
        support="corroborated" if len(origins) >= 2 else "single_source",
        # Only opposing positions dispute a claim; a hedge ("may") does not.
        disputed=canonical in in_conflict,
    )
