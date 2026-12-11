"""Build the items of ``scriptwriter/v2/dev``: v1's briefs without the facts the owner graded
false.

Why (ADR 0023): three facts the owner graded false passed Simone's judges and sit in v1's
briefs. The scriptwriter has no way to know they are false, so they would make it look wrong for
a research-agent mistake. v2 holds the same briefs with those facts taken out. v1 stays as it is,
so older runs stay linked to the exact briefs they were written from.

The facts are taken out by the gate's own rule (``agents.research.pipeline.gate.remove_facts``):
drop the facts, drop every summary, angle, key point and caveat that cited one (never "fixed" by
taking the ID out, because its wording may carry the fact), and drop the sources no remaining fact
cites. The gate's function takes a full brief, not a gated one, so the rule is applied again
here, to a gated brief.

Every new brief must then pass the scriptwriter's own input builder, which is stricter than the
gated-brief schema: it also needs every source a quote cites. A brief that fails stops the whole
build, so nothing half-made is ever written.

This module only builds the items; ``scripts.create_scriptwriter_dataset_v2`` reads v1, prints
what would change, and writes v2 to Langfuse.
"""

from dataclasses import dataclass

from langfuse.api import DatasetItem
from pydantic import JsonValue, ValidationError

from agents.research.pipeline.schemas import GatedBrief
from agents.scriptwriter.brief_to_model_input import (
    InvalidBriefError,
    build_model_input_from_brief,
    validate_brief,
)
from agents.scriptwriter.review_page_data import (
    FACTS_GRADED_FALSE_BY_OWNER_KEY,
    FACTS_REMOVED_BY_OWNER_KEY,
    read_fact_ids,
)

V1_ITEM_ID_PREFIX = "scriptwriter-v1-"
V2_ITEM_ID_PREFIX = "scriptwriter-v2-"


class DatasetV2BuildError(Exception):
    """A v2 brief couldn't be built; the message names the v1 item and is safe to print."""


@dataclass(frozen=True)
class RemovedParts:
    """What taking the owner's false facts out removed from one brief, for the dry run."""

    fact_ids: tuple[str, ...]
    was_summary_removed: bool
    was_angle_removed: bool
    was_answer_removed: bool  # a brief that answers a question loses its answer like its summary
    key_point_ids: tuple[str, ...]
    caveat_texts: tuple[str, ...]  # the scriptwriter sees caveats, so these are shown in full
    source_ids: tuple[str, ...]

    @property
    def is_empty(self) -> bool:
        return not self.fact_ids


@dataclass(frozen=True)
class DatasetV2Item:
    """One item of scriptwriter/v2/dev, ready to be written to Langfuse."""

    item_id: str  # "scriptwriter-v2-<simone brief id>"
    topic: str
    brief: JsonValue  # the cleaned gated brief, as JSON
    metadata: dict[str, JsonValue]
    removed_parts: RemovedParts


# --- removing facts by the gate's rule ------------------------------------------------------------


def remove_facts_from_gated_brief(
    brief: GatedBrief, fact_ids_to_remove: set[str]
) -> tuple[GatedBrief, RemovedParts]:
    """The brief without these facts and everything that cited them, and what was removed.

    Raises pydantic's ``ValidationError`` if what is left is not a gated brief (for example,
    fewer than 8 facts).
    """

    def cites_no_removed_fact(cited_fact_ids: list[str]) -> bool:
        return not fact_ids_to_remove.intersection(cited_fact_ids)

    kept_facts = [fact for fact in brief.claims if fact.id not in fact_ids_to_remove]
    cited_source_ids = {source_id for fact in kept_facts for source_id in fact.source_ids}
    kept_summary = brief.summary
    if kept_summary is not None and not cites_no_removed_fact(kept_summary.claim_ids):
        kept_summary = None
    kept_angle = brief.angle
    if kept_angle is not None and not cites_no_removed_fact(kept_angle.claim_ids):
        kept_angle = None
    kept_answer = brief.answer
    if kept_answer is not None and not cites_no_removed_fact(kept_answer.claim_ids):
        kept_answer = None
    kept_key_points = [
        key_point for key_point in brief.key_points if cites_no_removed_fact(key_point.claim_ids)
    ]
    kept_caveats = [caveat for caveat in brief.caveats if cites_no_removed_fact(caveat.claim_ids)]
    kept_sources = [source for source in brief.sources if source.id in cited_source_ids]
    new_brief = GatedBrief(
        topic=brief.topic,
        topic_type=brief.topic_type,
        researched_at=brief.researched_at,
        summary=kept_summary,
        angle=kept_angle,
        claims=kept_facts,
        key_points=kept_key_points,
        caveats=kept_caveats,
        sources=kept_sources,
        angle_question=brief.angle_question,
        angle_source=brief.angle_source,
        answer=kept_answer,
    )
    removed_parts = RemovedParts(
        fact_ids=tuple(fact.id for fact in brief.claims if fact.id in fact_ids_to_remove),
        was_summary_removed=brief.summary is not None and kept_summary is None,
        was_angle_removed=brief.angle is not None and kept_angle is None,
        was_answer_removed=brief.answer is not None and kept_answer is None,
        key_point_ids=tuple(
            key_point.id for key_point in brief.key_points if key_point not in kept_key_points
        ),
        caveat_texts=tuple(caveat.text for caveat in brief.caveats if caveat not in kept_caveats),
        source_ids=tuple(source.id for source in brief.sources if source not in kept_sources),
    )
    return new_brief, removed_parts


# --- building one v2 item -------------------------------------------------------------------------


def build_dataset_v2_item(v1_item: DatasetItem) -> DatasetV2Item:
    """The v2 item for one v1 item. Raises ``DatasetV2BuildError`` naming the item when its brief
    can't be read or what is left can't be read by the scriptwriter."""
    v1_metadata = read_item_metadata(v1_item)
    try:
        v1_brief = validate_brief(v1_item.input)
    except InvalidBriefError as brief_error:
        raise DatasetV2BuildError(
            f"{v1_item.id}: its v1 brief can't be read ({brief_error})"
        ) from None
    fact_ids_in_brief = {fact.id for fact in v1_brief.claims}
    owner_false_fact_ids = set(read_fact_ids(v1_metadata, FACTS_GRADED_FALSE_BY_OWNER_KEY))
    # A fact the judges already removed isn't in the brief, so there is nothing to take out.
    fact_ids_to_remove = owner_false_fact_ids & fact_ids_in_brief
    new_brief_json, removed_parts = build_new_brief_json(v1_item.id, v1_brief, fact_ids_to_remove)
    return DatasetV2Item(
        item_id=build_v2_item_id(v1_item.id),
        topic=v1_brief.topic,
        brief=new_brief_json,
        metadata=build_v2_metadata(v1_metadata, removed_parts),
        removed_parts=removed_parts,
    )


def build_new_brief_json(
    v1_item_id: str, v1_brief: GatedBrief, fact_ids_to_remove: set[str]
) -> tuple[JsonValue, RemovedParts]:
    """The cleaned brief as JSON, checked with the scriptwriter's own input builder."""
    try:
        new_brief, removed_parts = remove_facts_from_gated_brief(v1_brief, fact_ids_to_remove)
    except ValidationError as validation_error:
        problem_count = validation_error.error_count()
        raise DatasetV2BuildError(
            f"{v1_item_id}: removing {sorted(fact_ids_to_remove)} leaves a brief that isn't a "
            f"valid gated brief ({problem_count} problem(s))"
        ) from None
    new_brief_json: JsonValue = new_brief.model_dump(mode="json")
    try:
        build_model_input_from_brief(new_brief_json)
    except InvalidBriefError as brief_error:
        raise DatasetV2BuildError(
            f"{v1_item_id}: the scriptwriter couldn't read the cleaned brief ({brief_error})"
        ) from None
    return new_brief_json, removed_parts


def build_v2_item_id(v1_item_id: str) -> str:
    """ "scriptwriter-v1-<brief id>" becomes "scriptwriter-v2-<brief id>"."""
    return V2_ITEM_ID_PREFIX + v1_item_id.removeprefix(V1_ITEM_ID_PREFIX)


def build_v2_metadata(
    v1_metadata: dict[str, object], removed_parts: RemovedParts
) -> dict[str, JsonValue]:
    """v1's metadata, with the owner-false list replaced by the list of facts actually removed.

    The old list is dropped: the facts it pointed to are no longer in the brief.
    """
    v2_metadata: dict[str, JsonValue] = {}
    for key, value in v1_metadata.items():
        if key == FACTS_GRADED_FALSE_BY_OWNER_KEY:
            continue
        v2_metadata[key] = read_json_value(value)
    v2_metadata[FACTS_REMOVED_BY_OWNER_KEY] = list(removed_parts.fact_ids)
    return v2_metadata


def read_item_metadata(dataset_item: DatasetItem) -> dict[str, object]:
    """The item's metadata as a dictionary; empty when it has none."""
    metadata: object = dataset_item.metadata
    if isinstance(metadata, dict):
        return {str(key): value for key, value in metadata.items()}
    return {}


def read_json_value(value: object) -> JsonValue:
    """A metadata value as JSON. Langfuse metadata is JSON already, so this only narrows the
    type; anything else is kept as its text."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, list):
        return [read_json_value(element) for element in value]
    if isinstance(value, dict):
        return {str(key): read_json_value(element) for key, element in value.items()}
    return str(value)
