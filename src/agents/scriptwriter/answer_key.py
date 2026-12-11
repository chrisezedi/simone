"""Reading the scriptwriter answer key: the owner's and Gemini's ``human-*`` grades in Langfuse.

Each judge has one answer key score name (``human-`` plus the judge name with hyphens), kept
here in one place. Used by ``scripts.show_scriptwriter_answer_key`` (the totals) and the judge
test-set builder (``judge_test_set``), so both read the grades and name their graders the
same way:

- every score with a name is read, page by page, with its comment and metadata
- if one trace has more than one score of the same name, only the latest counts, and a
  warning names the trace
- the grader is ``graded_by`` in the score's metadata, where present. Gemini's grades say
  "gemini"; the first answer key says "another model, adopted by the owner as the answer key",
  which was also Gemini, so both count as "gemini". A score made in an annotation queue
  (source ANNOTATION) counts as "owner". Anything else counts as "unknown".
"""

from datetime import datetime
from typing import Protocol

from langfuse.api import GetScoresV3Response
from pydantic import BaseModel, ConfigDict, Field, JsonValue

from agents.scriptwriter.script_judges import ALL_SCRIPT_JUDGE_NAMES, ScriptJudgeName

ANSWER_KEY_SCORE_NAME_BY_JUDGE_NAME: dict[ScriptJudgeName, str] = {
    "easy_to_understand": "human-easy-to-understand",
    "hook_grabs_attention": "human-hook-grabs-attention",
    "ending_pays_off_hook": "human-ending-pays-off-hook",
    "script_grounding": "human-script-grounding",
}
# In the judges' order: easy to understand, hook, ending, grounding.
ANSWER_KEY_SCORE_NAMES: tuple[str, ...] = tuple(
    ANSWER_KEY_SCORE_NAME_BY_JUDGE_NAME[judge_name] for judge_name in ALL_SCRIPT_JUDGE_NAMES
)

# "details" brings back comment and metadata (empty without it); "subject" brings back the trace.
SCORE_FIELD_GROUPS = "details,subject"
SCORES_PAGE_SIZE = 100

GEMINI_GRADER = "gemini"
OWNER_GRADER = "owner"
UNKNOWN_GRADER = "unknown"
GRADER_ORDER = (GEMINI_GRADER, OWNER_GRADER, UNKNOWN_GRADER)
ANNOTATION_QUEUE_SOURCE = "ANNOTATION"
PASS_GRADE = "pass"
FAIL_GRADE = "fail"


def find_answer_key_score_name(judge_name: ScriptJudgeName) -> str:
    """The answer key's score name for this judge, e.g. "human-hook-grabs-attention"."""
    return ANSWER_KEY_SCORE_NAME_BY_JUDGE_NAME[judge_name]


# --- the part of the Langfuse client used here ----------------------------------------------------


class AnswerKeyScoresApi(Protocol):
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


# --- one score, as the answer key reads it --------------------------------------------------------


class ScoreSubject(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    kind: str
    id: str
    trace_id: str | None = Field(default=None, alias="traceId")


class AnswerKeyScore(BaseModel):
    """The fields of a Langfuse score the answer key needs.

    The config ID and data type are kept because correcting a score means sending the whole
    score again, and the correction must carry them over unchanged.
    """

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    id: str
    name: str
    value: str | bool | float
    source: str
    timestamp: datetime
    comment: str | None = None
    metadata: dict[str, JsonValue] | None = None
    subject: ScoreSubject | None = None
    config_id: str | None = Field(default=None, alias="configId")
    environment: str | None = None
    data_type: str | None = Field(default=None, alias="dataType")

    @property
    def trace_id(self) -> str:
        """The trace the score is on; a score with no trace stands alone under its own ID."""
        if self.subject is None:
            return self.id
        if self.subject.kind == "trace":
            return self.subject.id
        return self.subject.trace_id or self.id

    @property
    def grade(self) -> str:
        """The value as a lowercase grade: "pass", "fail", or whatever else was saved."""
        return str(self.value).strip().lower()


# --- reading --------------------------------------------------------------------------------------


class NoAnswerKeyScoreError(Exception):
    """The trace has no answer-key score for the judge, so there is nothing to correct."""


def read_every_score(
    scores_api: AnswerKeyScoresApi, score_name: str, trace_id: str | None = None
) -> list[AnswerKeyScore]:
    """Every score with this name (only on this trace, when one is given), page by page."""
    every_score: list[AnswerKeyScore] = []
    cursor: str | None = None
    while True:
        scores_page = scores_api.get_many(
            name=score_name,
            trace_id=trace_id,
            fields=SCORE_FIELD_GROUPS,
            limit=SCORES_PAGE_SIZE,
            cursor=cursor,
        )
        every_score += [
            AnswerKeyScore.model_validate_json(langfuse_score.json())
            for langfuse_score in scores_page.data
        ]
        cursor = scores_page.meta.cursor
        if not cursor or not scores_page.data:
            return every_score


def keep_latest_score_per_trace(
    score_name: str, every_score: list[AnswerKeyScore]
) -> list[AnswerKeyScore]:
    """One score per trace: the latest. Warns once for each trace that has more than one."""
    scores_by_trace_id: dict[str, list[AnswerKeyScore]] = {}
    for score in every_score:
        scores_by_trace_id.setdefault(score.trace_id, []).append(score)
    latest_scores: list[AnswerKeyScore] = []
    for trace_id, trace_scores in scores_by_trace_id.items():
        if len(trace_scores) > 1:
            print(
                f"Warning: trace {trace_id} has {len(trace_scores)} {score_name} scores; "
                "only the latest is counted"
            )
        latest_scores.append(max(trace_scores, key=lambda score: score.timestamp))
    return latest_scores


def find_latest_answer_key_score_on_trace(
    scores_api: AnswerKeyScoresApi, judge_name: ScriptJudgeName, trace_id: str
) -> AnswerKeyScore:
    """The judge's answer-key score on this trace: the latest, if there is more than one.

    Raises ``NoAnswerKeyScoreError`` when the trace has none. Warns when it has more than one.
    """
    score_name = find_answer_key_score_name(judge_name)
    trace_scores = read_every_score(scores_api, score_name, trace_id=trace_id)
    if not trace_scores:
        raise NoAnswerKeyScoreError(f"trace {trace_id} has no {score_name} score to correct")
    if len(trace_scores) > 1:
        print(
            f"Warning: trace {trace_id} has {len(trace_scores)} {score_name} scores; "
            "only the latest is used"
        )
    return max(trace_scores, key=lambda score: score.timestamp)


def find_grader(score: AnswerKeyScore) -> str:
    """The grader: gemini, owner or unknown (see the module docstring)."""
    graded_by = (score.metadata or {}).get("graded_by")
    if isinstance(graded_by, str):
        graded_by_lowercase = graded_by.lower()
        if GEMINI_GRADER in graded_by_lowercase or "another model" in graded_by_lowercase:
            return GEMINI_GRADER
        if OWNER_GRADER in graded_by_lowercase:
            return OWNER_GRADER
    if score.source.upper() == ANNOTATION_QUEUE_SOURCE:
        return OWNER_GRADER
    return UNKNOWN_GRADER
