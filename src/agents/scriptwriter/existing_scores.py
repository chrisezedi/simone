"""Reading which of a run's traces already have a score of a given name.

Used by the grading commands so a script is never graded twice: ``save_scriptwriter_grades``
refuses a script that already has the score, and ``create_scriptwriter_grading_queue`` leaves a
script out of the queue when it already has every score the queue asks for.
"""

from typing import Protocol

from langfuse.api import GetScoresV3Response
from pydantic import BaseModel, ConfigDict, Field

# "subject" brings back the trace each score is on.
SCORE_FIELD_GROUPS = "subject"
SCORES_PAGE_SIZE = 100


class LangfuseScoresApi(Protocol):
    """Langfuse's ``api.scores``: only ``get_many``, which lists scores a page at a time."""

    def get_many(
        self,
        *,
        limit: int | None = None,
        cursor: str | None = None,
        fields: str | None = None,
        name: str | None = None,
        trace_id: str | None = None,
    ) -> GetScoresV3Response: ...


class ScoreSubject(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    kind: str
    id: str
    trace_id: str | None = Field(default=None, alias="traceId")


class ScoreOnTrace(BaseModel):
    """The fields of a Langfuse score the grading commands need."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    id: str
    subject: ScoreSubject | None = None

    @property
    def trace_id(self) -> str | None:
        """The trace the score is on (an observation's score is on its trace too)."""
        if self.subject is None:
            return None
        if self.subject.kind == "trace":
            return self.subject.id
        return self.subject.trace_id


def read_scores_on_traces(
    scores_api: LangfuseScoresApi, score_name: str, trace_ids: list[str]
) -> list[ScoreOnTrace]:
    """Every score with this name on these traces, page by page."""
    every_score: list[ScoreOnTrace] = []
    if not trace_ids:
        return every_score
    cursor: str | None = None
    while True:
        scores_page = scores_api.get_many(
            name=score_name,
            trace_id=",".join(trace_ids),
            fields=SCORE_FIELD_GROUPS,
            limit=SCORES_PAGE_SIZE,
            cursor=cursor,
        )
        every_score += [
            ScoreOnTrace.model_validate_json(langfuse_score.json())
            for langfuse_score in scores_page.data
        ]
        cursor = scores_page.meta.cursor
        if not cursor or not scores_page.data:
            return every_score


def find_trace_ids_with_the_score(
    scores_api: LangfuseScoresApi, score_name: str, trace_ids: list[str]
) -> set[str]:
    """Which of these traces already have a score with this name (from anyone)."""
    existing_scores = read_scores_on_traces(scores_api, score_name, trace_ids)
    return {
        existing_score.trace_id
        for existing_score in existing_scores
        if existing_score.trace_id is not None
    }
