"""Read what the grade scripts and evals need from Langfuse, as small typed models.

Langfuse's own response types are unions keyed by data type and subject kind; each object is turned
into JSON and validated into the models below, so the rest of the code sees plain typed fields.
"""

from datetime import datetime

from langfuse import Langfuse
from pydantic import BaseModel, ConfigDict, Field, JsonValue

from agents.research.pipeline.schemas import Brief

ROOT_STEP = "simone-research-brief"
FACT_PREFIX = "fact "  # matches agents.research.pipeline.run.FACT_STEP_PREFIX
PAGE_SIZE = 100


class _Loose(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class Step(_Loose):
    id: str
    name: str | None = None
    parent_id: str | None = Field(default=None, alias="parentObservationId")
    environment: str | None = None
    end_time: datetime | None = Field(default=None, alias="endTime")
    input: JsonValue = None
    output: str | None = None


class Subject(_Loose):
    kind: str
    id: str
    trace_id: str | None = Field(default=None, alias="traceId")


class Score(_Loose):
    id: str
    name: str
    value: str | bool | float
    comment: str | None = None
    timestamp: datetime
    subject: Subject | None = None


class _Cursor(_Loose):
    cursor: str | None = None


def _steps(lf: Langfuse, trace_id: str, *, fields: str, name: str | None = None) -> list[Step]:
    steps: list[Step] = []
    cursor: str | None = None
    while True:
        page = lf.api.observations.get_many(
            trace_id=trace_id, name=name, limit=PAGE_SIZE, cursor=cursor, fields=fields
        )
        steps += [Step.model_validate_json(o.json()) for o in page.data]
        cursor = _Cursor.model_validate_json(page.meta.json()).cursor
        if not cursor or not page.data:
            return steps


def trace_steps(
    lf: Langfuse, trace_id: str, *, with_io: tuple[str, ...] = (ROOT_STEP,)
) -> list[Step]:
    """Every step (observation) in one trace. Input and output are fetched only for the steps
    named in ``with_io`` (by default the brief step): fetching them for every step at once
    carries every page Simone read and times out."""
    full = {
        s.id: s for name in with_io for s in _steps(lf, trace_id, fields="core,basic,io", name=name)
    }
    return [full.get(s.id, s) for s in _steps(lf, trace_id, fields="core,basic")]


def scores(
    lf: Langfuse,
    *,
    trace_id: str | None = None,
    name: str | None = None,
    environment: str | None = None,
) -> list[Score]:
    """Scores matching the filters, with their subject (which trace or step they belong to)."""
    found: list[Score] = []
    cursor: str | None = None
    while True:
        page = lf.api.scores.get_many(
            trace_id=trace_id,
            name=name,
            environment=environment,
            limit=PAGE_SIZE,
            cursor=cursor,
            fields="core,details,subject",
        )
        found += [Score.model_validate_json(s.json()) for s in page.data]
        cursor = _Cursor.model_validate_json(page.meta.json()).cursor
        if not cursor or not page.data:
            return found


def root_step(steps: list[Step]) -> Step:
    for step in steps:
        if step.name == ROOT_STEP:
            return step
    raise LookupError(f"no '{ROOT_STEP}' step in this trace")


def brief_of(root: Step) -> Brief:
    if root.output is None:
        raise LookupError("the brief step has no output")
    return Brief.model_validate_json(root.output)


def fact_steps(steps: list[Step], root: Step) -> dict[str, str]:
    """claim id -> step id, for the ``fact Cn`` steps directly under the brief step."""
    return {
        s.name.removeprefix(FACT_PREFIX): s.id
        for s in steps
        if s.name and s.name.startswith(FACT_PREFIX) and s.parent_id == root.id
    }
