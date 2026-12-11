"""Write grade scores (human or eval) to Langfuse, safely re-runnable.

Langfuse replaces a score only when its id, name and calendar date all match, and allows just 50
score deletions a day. So every score has a fixed id (``{trace}-{key}-{name}``) and keeps the
timestamp it was first written with; re-running after an edit replaces it instead of adding a
second one. A comment that becomes empty is sent as one space, because leaving the comment out
would keep the old one.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime

from langfuse import Langfuse
from langfuse.api import ConfigCategory, ScoreConfigDataType
from pydantic import JsonValue

from agents.research.evals.langfuse_read import Score, scores

PASS_FAIL_UNSURE = [
    ConfigCategory(label="pass", value=1),
    ConfigCategory(label="unsure", value=0.5),
    ConfigCategory(label="fail", value=0),
]
BLANK_COMMENT = " "


@dataclass(frozen=True)
class ScoreSpec:
    """One score's Langfuse config. Configs are immutable once created (only archivable)."""

    name: str
    data_type: ScoreConfigDataType
    description: str


def categorical(name: str, description: str) -> ScoreSpec:
    return ScoreSpec(name, ScoreConfigDataType("CATEGORICAL"), description)


def boolean(name: str, description: str) -> ScoreSpec:
    return ScoreSpec(name, ScoreConfigDataType("BOOLEAN"), description)


def ensure_configs(lf: Langfuse, specs: list[ScoreSpec]) -> dict[str, str]:
    """Config ids by name, creating any spec that is missing (pass / unsure / fail for
    categorical ones)."""
    have = {c.name: c.id for c in lf.api.score_configs.get(limit=100).data}
    for spec in specs:
        if spec.name not in have:
            categorical_type = spec.data_type == ScoreConfigDataType("CATEGORICAL")
            created = lf.api.score_configs.create(
                name=spec.name,
                data_type=spec.data_type,
                categories=PASS_FAIL_UNSURE if categorical_type else None,
                description=spec.description,
            )
            have[spec.name] = created.id
    return have


@dataclass(frozen=True)
class GradeScore:
    """One score to write. ``value``: a categorical grade or text (str), or a boolean."""

    name: str
    value: str | bool
    comment: str
    key: str  # claim id, or "brief"
    step_id: str | None  # the fact step, or None for the whole trace
    text: bool = False  # a free-text score rather than a categorical one
    metadata: Mapping[str, JsonValue] = field(default_factory=dict)


def write_scores(
    lf: Langfuse,
    trace_id: str,
    environment: str | None,
    grades: list[GradeScore],
    configs: Mapping[str, str],
) -> None:
    """Send ``grades`` for one trace (replacing earlier ones with the same id), then flush."""
    earlier: dict[str, Score] = {s.id: s for s in scores(lf, trace_id=trace_id)}
    now = datetime.now(UTC)
    for grade in grades:
        score_id = f"{trace_id}-{grade.key}-{grade.name}"
        before = earlier.get(score_id)
        comment = grade.comment or (
            BLANK_COMMENT if before and (before.comment or "").strip() else None
        )
        timestamp = before.timestamp if before else now
        metadata = dict(grade.metadata) or None
        if isinstance(grade.value, bool):
            lf.create_score(
                name=grade.name,
                value=1.0 if grade.value else 0.0,
                data_type="BOOLEAN",
                score_id=score_id,
                trace_id=trace_id,
                observation_id=grade.step_id,
                config_id=configs.get(grade.name),
                comment=comment,
                metadata=metadata,
                environment=environment,
                timestamp=timestamp,
            )
        else:
            lf.create_score(
                name=grade.name,
                value=grade.value,
                data_type="TEXT" if grade.text else "CATEGORICAL",
                score_id=score_id,
                trace_id=trace_id,
                observation_id=grade.step_id,
                config_id=configs.get(grade.name),
                comment=comment,
                metadata=metadata,
                environment=environment,
                timestamp=timestamp,
            )
    lf.flush()
