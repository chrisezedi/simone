"""Request and response bodies for the API; they match the contracts exactly."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    ValidationError,
    field_validator,
)

from agents.research.pipeline.check_main_answer import MAIN_ANSWER_FAILED
from agents.research.pipeline.gate import MIN_VERIFIED
from agents.research.pipeline.main_answer import ANSWER_CLAIM_ID
from agents.research.pipeline.schemas import (
    AngleSource,
    Cited,
    Claim,
    GatedBrief,
    KeyPoint,
    Quote,
    Source,
)
from agents.research.rulebook import check_name
from core.api.card import CardOut, CardStep, card_for, dollars_as_shown
from core.api.video_credits import CreditLineOut, credit_lines
from core.db.briefs_repo import (
    BriefRecord,
    BriefSummary,
    RetryResearchOutcome,
    Status,
    TopicType,
    VerdictRow,
)
from core.db.scripts_repo import ScriptRecord, ScriptRequestOutcome, ScriptStatus
from core.db.videos_repo import (
    VideoRecord,
    VideoRequestOutcome,
    VideoStatus,
    VideoStep,
    VideoStopOutcome,
    VideoStyle,
)
from core.finished_video_store import VideoFileState, video_file_state_on_this_computer

TOPIC_MIN = 1
TOPIC_MAX = 200
TOPIC_ERROR = "topic must be 1\u2013200 characters"


class CreateBriefRequest(BaseModel):
    topic: str
    force: bool = False  # accepted, no effect until feature 8

    @field_validator("topic")
    @classmethod
    def _trim_and_check(cls, value: str) -> str:
        trimmed = value.strip()
        if not TOPIC_MIN <= len(trimmed) <= TOPIC_MAX:
            raise ValueError(TOPIC_ERROR)
        return trimmed


OWNER_NOTE_MAX_CHARACTERS = 5000  # after trimming
NOTE_TOO_LONG = f"A note can be at most {OWNER_NOTE_MAX_CHARACTERS} characters."
INVALID_NOTE_REQUEST = "A note needs its text and whether it was addressed."


class OwnerNoteRequest(BaseModel):
    """The owner's note on a card (``PUT /briefs/{id}/note``). The text is trimmed before its
    length is checked; empty text clears the note."""

    text: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=OWNER_NOTE_MAX_CHARACTERS)
    ]
    addressed: bool


class CreateBriefResponse(BaseModel):
    id: str
    status: Literal["running"]


class WriteScriptResponse(BaseModel):
    id: str
    script_status: Literal["writing"]


class MakeVideoResponse(BaseModel):
    id: str
    video_status: Literal["waiting"]


class StopVideoResponse(BaseModel):
    id: str
    # "failed": it was waiting and stopped at once; "making": it stops at the job's next check.
    video_status: Literal["failed", "making"]


# Why ``POST /briefs/{id}/script`` refuses, in plain words (shown on the board as they are).
SCRIPT_REFUSALS: dict[ScriptRequestOutcome, tuple[int, str]] = {
    "no_such_brief": (404, "not found"),
    "experiment_brief": (409, "This brief came from an experiment; it isn't on the board"),
    "brief_not_finished": (409, "This brief's research isn't finished"),
    "brief_not_passed": (409, "This brief didn't pass its checks, so it can't get a script"),
    "already_writing": (409, "A script is already being written for this brief"),
    "already_written": (409, "This brief already has a script"),
}

# Why ``POST /briefs/{id}/retry`` refuses, in plain words (shown on the board as they are).
RETRY_RESEARCH_REFUSALS: dict[RetryResearchOutcome, tuple[int, str]] = {
    "no_such_brief": (404, "not found"),
    "experiment_brief": (409, "This brief came from an experiment; it isn't on the board"),
    "still_running": (409, "This brief's research is still running"),
    "brief_passed": (409, "This brief passed its checks, so there's nothing to retry"),
    "already_retried": (409, "This brief was already retried"),
}

# Why ``POST /briefs/{id}/video`` refuses, in plain words (shown on the board as they are).
VIDEO_REFUSALS: dict[VideoRequestOutcome, tuple[int, str]] = {
    "no_such_brief": (404, "not found"),
    "experiment_brief": (409, "This brief came from an experiment; it isn't on the board"),
    "no_ready_script": (409, "This brief has no ready script yet"),
    "already_queued": (409, "This brief's video is already waiting or being made"),
    "already_made": (409, "This brief already has a video"),
}

# Why ``POST /briefs/{id}/video/stop`` refuses, in plain words.
VIDEO_STOP_REFUSALS: dict[VideoStopOutcome, tuple[int, str]] = {
    "no_such_brief": (404, "not found"),
    "not_running": (409, "This brief's video isn't waiting or being made"),
}


class VerdictOut(BaseModel):
    criterion: Literal["M1", "M2", "M3"]
    check_name: str  # plain words, e.g. "Quote check"
    source: Literal["code", "judge"]
    claim_id: str | None
    fact: str | None  # the claim's text, so a person needn't look up the id
    verdict: Literal["pass", "fail", "unsure"] | None  # None on a judge row: refused or cut off
    reason: str | None

    @classmethod
    def from_row(cls, row: VerdictRow, brief: GatedBrief | None) -> "VerdictOut":
        return cls(
            criterion=row.criterion,
            check_name=check_name(row.criterion, row.source),
            source=row.source,
            claim_id=row.claim_id,
            fact=_snapshot_text(row.fact) or _fact_text(brief, row.claim_id),
            verdict=row.verdict,
            reason=row.reason,
        )


def _snapshot_text(snapshot: JsonValue | None) -> str | None:
    """A judge row's fact text, from the snapshot taken when it was judged (so a removed fact
    keeps its text)."""
    if not isinstance(snapshot, dict):
        return None
    text = snapshot.get("text")
    return text if isinstance(text, str) else None


def _fact_text(brief: GatedBrief | None, claim_id: str | None) -> str | None:
    if brief is None or claim_id is None:
        return None
    return next((claim.text for claim in brief.claims if claim.id == claim_id), None)


def _display_versions(judged_with: dict[str, JsonValue] | None) -> dict[str, str] | None:
    """The judge versions in plain words, e.g. ``{"M2": "typesafe/jev-1.14", "M3":
    "anthropic/claude-sonnet-5.5 \u00b7 simone/judge-true v1"}``."""
    if judged_with is None:
        return None
    shown: dict[str, str] = {}
    for criterion, version in judged_with.items():
        if not isinstance(version, dict):
            continue
        parts: list[str] = []
        model = version.get("model")
        if isinstance(model, str):
            parts.append(model)
        prompt = version.get("prompt_version")  # stored as "simone/judge-true@1"
        if isinstance(prompt, str):
            name, _, number = prompt.rpartition("@")
            parts.append(f"{name} v{number}" if name else prompt)
        if parts:
            shown[criterion] = " \u00b7 ".join(parts)
    return shown


class BriefSummaryOut(BaseModel):
    id: str
    topic: str
    topic_type: TopicType | None
    status: Status
    passed: bool | None
    error_detail: str | None
    schema_version: int
    rulebook_version: int | None
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None  # when the run ended; None while running, or when unknown
    facts_judged: bool  # the judges gate ran (judged_with is set); an error brief may be partial
    judged_with: dict[str, str] | None  # the judge versions, per check; None when not judged
    # The question the brief answers, once known (angle first); None on old briefs.
    angle_question: str | None
    angle_source: AngleSource | None
    angle_attempt: int | None  # 1, or 2 for Simone's second angle; None on old briefs
    # After Simone's second angle: her first question and why it didn't work, in plain words.
    first_angle_question: str | None
    first_angle_failure: str | None
    card: CardOut  # what the board shows, decided here (core.api.card)

    @classmethod
    def from_summary(cls, summary: BriefSummary) -> "BriefSummaryOut":
        return cls(
            id=summary.id,
            topic=summary.topic,
            topic_type=summary.topic_type,
            status=summary.status,
            passed=summary.passed,
            error_detail=summary.error_detail,
            schema_version=summary.schema_version,
            rulebook_version=summary.rulebook_version,
            created_at=summary.created_at,
            updated_at=summary.updated_at,
            finished_at=summary.finished_at,
            facts_judged=summary.judged_with is not None,
            judged_with=_display_versions(summary.judged_with),
            angle_question=summary.angle_question,
            angle_source=summary.angle_source,
            angle_attempt=summary.angle_attempt,
            first_angle_question=summary.first_angle_question,
            first_angle_failure=summary.first_angle_failure,
            card=card_for(summary),
        )


Checked = Literal["pass", "unsure", "not judged"]


class ClaimOut(Claim):
    """A fact as the customer sees it: the stored claim plus the gate's mark (not stored in the
    brief document; read from the verdict rows)."""

    checked: Checked
    unsure_reason: str | None  # the judges' reason when ``checked`` is "unsure"


class BriefDocOut(BaseModel):
    """``GatedBrief`` with each claim carrying its ``checked`` mark."""

    model_config = ConfigDict(extra="forbid")

    topic: str
    topic_type: Literal["evergreen", "current"]
    researched_at: datetime
    summary: Cited | None
    angle: Cited | None  # old briefs only
    claims: list[ClaimOut]
    key_points: list[KeyPoint]
    caveats: list[Cited]
    sources: list[Source]
    # A brief that answers a question (schema v3/v4); all None on an old brief.
    angle_question: str | None
    angle_source: AngleSource | None
    answer: Cited | None
    answer_is_checked: bool  # the judges checked the answer (never on an old brief)


class RemovedFactOut(BaseModel):
    id: str
    fact: str | None
    quotes: list[Quote]
    removed_by: str  # plain check names, e.g. "Accuracy check"
    reason: str | None  # the removing judge's reason
    sources: list[str]  # URLs


class UnsureFactOut(BaseModel):
    """A fact the judges couldn't confirm: kept in a passed brief, but not counted towards the
    minimum of verified facts (so it can be why a brief failed its checks)."""

    id: str
    fact: str | None
    reason: str | None  # the unsure judge's reason


class FactCheckCountsOut(BaseModel):
    """How the judged facts came out: each fact counted once, by its gate outcome."""

    checked: int
    passed: int  # passed both judges: these count towards the minimum
    unsure: int
    removed: int
    needed: int  # how many must pass for the brief to pass (the gate's minimum)


class _Snapshot(BaseModel):
    """A judge row's snapshot of the fact as judged."""

    text: str
    quotes: list[Quote] = Field(default_factory=list)
    source_ids: list[str] = Field(default_factory=list)


def _snapshot(row: VerdictRow) -> _Snapshot | None:
    if row.fact is None:
        return None
    try:
        return _Snapshot.model_validate(row.fact)
    except ValidationError:
        return None


def _judge_rows_by_fact(rows: list[VerdictRow]) -> dict[str, list[VerdictRow]]:
    """Judge rows grouped by fact id, in the order they were saved. Code rows are ignored, and so
    are the main answer's own rows: its sentence is not a fact, so it is never counted or listed
    as one."""
    grouped: dict[str, list[VerdictRow]] = {}
    for row in rows:
        if row.source == "judge" and row.claim_id not in (None, ANSWER_CLAIM_ID):
            grouped.setdefault(row.claim_id, []).append(row)
    return grouped


def _quote_statuses(sources: JsonValue | None) -> list[str]:
    if not isinstance(sources, list):
        return []
    statuses: list[str] = []
    for item in sources:
        if isinstance(item, dict):
            status = item.get("status")
            if isinstance(status, str):
                statuses.append(status)
    return statuses


def _removes(row: VerdictRow) -> bool:
    """Whether this judge's verdict is what removed its fact (the gate's outcome rules)."""
    if row.criterion == "M3":
        return row.verdict in ("fail", None)  # failed, or refused / cut off
    statuses = _quote_statuses(row.judge_sources)
    no_quote_checkable = bool(statuses) and all(s == "no_page" for s in statuses)
    return row.verdict == "fail" or no_quote_checkable


def _judge_urls(sources: JsonValue | None) -> list[str]:
    if not isinstance(sources, list):
        return []
    urls: list[str] = []
    for item in sources:
        if isinstance(item, dict):
            url = item.get("url")
            if isinstance(url, str):
                urls.append(url)
    return urls


def _removed_fact(
    claim_id: str, rows: list[VerdictRow], source_urls: dict[str, str]
) -> RemovedFactOut:
    snapshot = next((s for s in map(_snapshot, rows) if s is not None), None)
    removing = [r for r in rows if _removes(r)] or rows
    urls: list[str] = []
    for row in removing:
        if row.criterion == "M3":
            urls += _judge_urls(row.judge_sources)  # what the accuracy check read
        elif snapshot is not None:  # the pages the fact's quotes came from
            urls += [source_urls[sid] for sid in snapshot.source_ids if sid in source_urls]
    reasons = [r.reason for r in removing if r.reason]
    return RemovedFactOut(
        id=claim_id,
        fact=snapshot.text if snapshot is not None else None,
        quotes=snapshot.quotes if snapshot is not None else [],
        removed_by=", ".join(dict.fromkeys(check_name(r.criterion, r.source) for r in removing)),
        reason="\n".join(reasons) or None,
        sources=list(dict.fromkeys(urls)),
    )


def removed_facts(record: BriefRecord, source_urls: dict[str, str]) -> list[RemovedFactOut]:
    """Facts the gate removed, read from the verdict snapshots (so also on insufficient briefs).

    ``source_urls`` maps the run's source ids to URLs; the brief's own sources fill any gaps."""
    urls = {s.id: s.url for s in record.brief.sources} if record.brief is not None else {}
    urls.update(source_urls)
    return [
        _removed_fact(claim_id, rows, urls)
        for claim_id, rows in _judge_rows_by_fact(record.verdicts).items()
        if any(r.outcome == "removed" for r in rows)
    ]


def unsure_facts(record: BriefRecord) -> list[UnsureFactOut]:
    """Facts the judges were unsure about, read from the verdict snapshots (so also on
    insufficient briefs)."""
    unsure: list[UnsureFactOut] = []
    for claim_id, rows in _judge_rows_by_fact(record.verdicts).items():
        if {r.outcome for r in rows} != {"unsure"}:
            continue
        snapshot = next((s for s in map(_snapshot, rows) if s is not None), None)
        reasons = [r.reason for r in rows if r.verdict == "unsure" and r.reason]
        unsure.append(
            UnsureFactOut(
                id=claim_id,
                fact=snapshot.text if snapshot is not None else None,
                reason="\n".join(reasons) or None,
            )
        )
    return unsure


def fact_check_counts(record: BriefRecord) -> FactCheckCountsOut | None:
    """The judged facts counted by outcome, or ``None`` when no fact was judged. Also ``None``
    when the main answer failed its check: only its 1 to 3 facts were judged then, so a count
    next to the minimum would name the wrong reason."""
    if record.error_detail == MAIN_ANSWER_FAILED:
        return None
    by_fact = _judge_rows_by_fact(record.verdicts)
    if not by_fact:
        return None
    outcomes = [{r.outcome for r in rows} for rows in by_fact.values()]
    removed = sum(1 for o in outcomes if "removed" in o)
    passed = sum(1 for o in outcomes if o == {"kept"})
    return FactCheckCountsOut(
        checked=len(outcomes), passed=passed, unsure=len(outcomes) - removed - passed,
        removed=removed, needed=MIN_VERIFIED,
    )  # fmt: skip


def _checked(rows: list[VerdictRow]) -> tuple[Checked, str | None]:
    outcomes = {r.outcome for r in rows}
    if outcomes == {"kept"}:
        return "pass", None
    if outcomes == {"unsure"}:
        reasons = [r.reason for r in rows if r.verdict == "unsure" and r.reason]
        return "unsure", "\n".join(reasons) or None
    return "not judged", None  # no judge rows: an experiment or pre-gate brief


def brief_doc(brief: GatedBrief, verdicts: list[VerdictRow]) -> BriefDocOut:
    by_fact = _judge_rows_by_fact(verdicts)
    claims: list[ClaimOut] = []
    for claim in brief.claims:
        checked, reason = _checked(by_fact.get(claim.id, []))
        claims.append(
            ClaimOut.model_validate(
                {**claim.model_dump(), "checked": checked, "unsure_reason": reason}
            )
        )
    return BriefDocOut(
        topic=brief.topic,
        topic_type=brief.topic_type,
        researched_at=brief.researched_at,
        summary=brief.summary,
        angle=brief.angle,
        claims=claims,
        key_points=brief.key_points,
        caveats=brief.caveats,
        sources=brief.sources,
        angle_question=brief.angle_question,
        angle_source=brief.angle_source,
        answer=brief.answer,
        answer_is_checked=brief.answer_is_checked,
    )


class ScriptFrameOut(BaseModel):
    """One frame of a script, as the panel shows it."""

    title: str
    voiceover: str  # the words spoken
    scene: str  # what the viewer sees


class ScriptOut(BaseModel):
    """A board brief's script: its status and, once ready, its frames in order."""

    status: ScriptStatus
    prompt_name: str
    prompt_version: int | None  # "Written with prompt v{n}"
    frames: list[ScriptFrameOut]  # empty unless the script is ready
    failure_reason: str | None  # plain words, when the script failed

    @classmethod
    def from_record(cls, record: ScriptRecord) -> "ScriptOut":
        return cls(
            status=record.status,
            prompt_name=record.prompt_name,
            prompt_version=record.prompt_version,
            frames=_script_frames(record.script),
            failure_reason=record.failure_reason,
        )


class _StoredFrame(BaseModel):
    title: str
    voiceover: str
    scene: str


class _StoredScript(BaseModel):
    """The part of a stored script the panel reads (extra fields are ignored)."""

    frames: list[_StoredFrame]


def _script_frames(stored: dict[str, object] | None) -> list[ScriptFrameOut]:
    if stored is None:
        return []
    try:
        script = _StoredScript.model_validate(stored)
    except ValidationError:
        return []
    return [
        ScriptFrameOut(title=f.title, voiceover=f.voiceover, scene=f.scene) for f in script.frames
    ]


class VideoOut(BaseModel):
    """A board brief's video: where it is, and how it ended."""

    status: VideoStatus
    style: VideoStyle  # "photo" (the first videos), "3d", or "editorial" (ADR 0056)
    step: CardStep | None  # while making, e.g. "Step 5 of 8: Writing chapter 3 of 6"
    chapters_done: int | None
    chapter_count: int | None
    failed_step: VideoStep | None  # where it stopped, when it failed
    reason: str | None  # plain words, when it failed
    video_path: str | None  # where it was saved, once ready
    file_present: bool  # a ready video's file is still where it was saved, and can be opened
    # "ready" (it plays), "missing" (moved or deleted), or "cannot_open" (there, but the server
    # isn't allowed to read it); "missing" too while the video isn't made.
    file_state: VideoFileState
    cost_usd: float  # the total across every try
    cost_anthropic_usd: float  # paid from the Anthropic credit (through OpenRouter's BYOK)
    cost_openrouter_usd: float  # paid from the OpenRouter balance
    cost_limit_usd: (
        float  # what this video may spend in all; Retry raises it by $4 (the per-try limit)
    )
    notes: list[str]  # plain words, e.g. "No free photo of Ada Lovelace; shown as a stand-in"
    part_names: list[str]  # the part-name labels shown, e.g. "Connecting rod"
    credits: list[CreditLineOut]
    can_show_in_folder: bool  # the server can open Finder (it runs on a Mac)

    @classmethod
    def from_record(
        cls,
        record: VideoRecord,
        card: CardOut,
        *,
        can_show_in_folder: bool,
        post_draft_cost_usd: Decimal | None = None,
    ) -> "VideoOut":
        # The post's drafts are paid through OpenRouter, so they add to its part and the total,
        # and the panel agrees with the card.
        openrouter_dollars = record.cost_openrouter_usd + (post_draft_cost_usd or Decimal(0))
        total_dollars = record.cost_anthropic_usd + openrouter_dollars
        file_state: VideoFileState = (
            "missing"
            if record.video_path is None
            else video_file_state_on_this_computer(record.video_path)
        )
        return cls(
            status=record.status,
            style=record.style,
            step=card.step if record.status == "making" else None,
            chapters_done=record.chapters_done,
            chapter_count=record.chapter_count,
            failed_step=record.failed_step,
            reason=record.failure_reason,
            video_path=record.video_path,
            file_present=file_state == "ready",
            file_state=file_state,
            cost_usd=dollars_as_shown(total_dollars),
            cost_anthropic_usd=float(record.cost_anthropic_usd),
            cost_openrouter_usd=float(openrouter_dollars),
            cost_limit_usd=float(record.cost_limit_usd),
            notes=_strings(record.notes),
            part_names=_strings(record.part_names),
            credits=credit_lines(record.style, record.credits),
            can_show_in_folder=can_show_in_folder,
        )


def _strings(stored: list[object] | None) -> list[str]:
    """A stored JSON list's text items (anything else is left out)."""
    return [item for item in stored or [] if isinstance(item, str)]


class BriefOut(BriefSummaryOut):
    brief: BriefDocOut | None  # schema v2 plus the checked marks; v1 documents read as v2
    verdicts: list[VerdictOut]
    removed_facts: list[RemovedFactOut]  # empty when the facts were not judged
    unsure_facts: list[UnsureFactOut]  # empty when the facts were not judged
    fact_check_counts: FactCheckCountsOut | None  # None when the facts were not judged
    script: ScriptOut | None  # None: the brief has no script (yet)
    video: VideoOut | None  # None: the brief has no video (yet)

    @classmethod
    def from_record(
        cls,
        record: BriefRecord,
        source_urls: dict[str, str],
        script: ScriptRecord | None,
        video: VideoRecord | None = None,
        *,
        can_show_in_folder: bool = False,
    ) -> "BriefOut":
        summary = BriefSummaryOut.from_summary(record)
        return cls(
            **summary.model_dump(),
            brief=brief_doc(record.brief, record.verdicts) if record.brief is not None else None,
            verdicts=[VerdictOut.from_row(v, record.brief) for v in record.verdicts],
            removed_facts=removed_facts(record, source_urls),
            unsure_facts=unsure_facts(record),
            fact_check_counts=fact_check_counts(record),
            script=ScriptOut.from_record(script) if script is not None else None,
            video=(
                VideoOut.from_record(
                    video,
                    summary.card,
                    can_show_in_folder=can_show_in_folder,
                    post_draft_cost_usd=record.post_draft_cost_usd,
                )
                if video is not None
                else None
            ),
        )


class BriefListOut(BaseModel):
    items: list[BriefSummaryOut]
    next_cursor: str | None


class ErrorOut(BaseModel):
    error: str
