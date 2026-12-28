"""The board's post draft job: write the title and description for one finished video.

Where it sits: the owner presses Publish -> the post is saved with its first draft ``writing``
-> the server submits this job to the research pool -> **the job** writes the draft -> the
review panel shows it.

What one job does, in order (as ``core/board_script_job.py`` does for scripts):
1. reads the brief, the script's narration and the post, exactly as stored;
2. fetches the ``production`` publisher prompt (a failed fetch fails only this draft);
3. records the prompt version and model on the post;
4. writes the draft inside one Langfuse trace, counting its cost;
5. saves the draft, or marks it failed with a plain-words reason. The post already holds the
   topic as its title and no description, so a failed draft needs nothing more.

The raw error goes to the server log; the panel only ever shows the plain reason. Every write
is guarded on the post still holding the very draft this job started with (see ``posts_repo``),
so a job cut off by shutdown or by a restart changes nothing, and neither does an older draft's
job that finishes after a newer draft has started.
"""

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from pydantic import BaseModel, ConfigDict, ValidationError

from agents.publisher.post_draft_clean_up import fallback_post_title_from_topic
from agents.publisher.write_post_draft import (
    WRITE_POST_PROMPT_NAME,
    PostWriterLLMClient,
    WrittenPostDraft,
    write_post_draft,
)
from agents.research.pipeline.schemas import GatedBrief
from agents.scriptwriter.brief_to_model_input import InvalidBriefError, validate_brief
from core.costs import metered
from core.db.briefs_repo import StoredBriefDocument, get_stored_brief_document
from core.db.connection import SessionFactory
from core.db.posts_repo import (
    fail_draft,
    finish_draft,
    get_post_for_brief,
    record_draft_prompt_and_model,
)
from core.db.scripts_repo import get_script_for_brief
from core.llm.errors import ErrorKind, LLMCallError
from core.model_error_reasons import REASON_BY_MODEL_ERROR_ANY_JOB, WENT_WRONG_REASON
from core.prompt_store import FetchedPrompt, PromptUnavailableError, reason_for_the_card
from core.tracing import PostDraftTrace, PostDraftTracer

logger = logging.getLogger(__name__)

# The plain-words reasons a failed draft shows on the review panel, next to Write again.
BRIEF_UNREADABLE_REASON = "The brief couldn't be read"
SCRIPT_UNREADABLE_REASON = "The script couldn't be read"
PROMPT_UNREADABLE_REASON = "The post-writing prompt couldn't be read"
_REASON_BY_MODEL_ERROR: dict[ErrorKind, str] = {
    **REASON_BY_MODEL_ERROR_ANY_JOB,
    "truncated": "The post text was longer than the model may write",
    "schema": "The writing model's answer didn't fit the post form",
}


def reason_for_post_model_error(kind: ErrorKind) -> str:
    """The plain-words reason for a failed model call while writing a post."""
    return _REASON_BY_MODEL_ERROR.get(kind, WENT_WRONG_REASON)


class ProductionPromptSource(Protocol):
    """Fetches the ``production`` version of a prompt (``LangfusePromptSource`` does)."""

    def get(self, name: str) -> FetchedPrompt: ...


@dataclass(frozen=True)
class PostDraftJobDeps:
    """Everything a draft job uses. The server builds it once; tests pass fakes."""

    sessions: SessionFactory
    llm_client: PostWriterLLMClient  # an LLMClient built with PUBLISHER_PINS
    prompts: ProductionPromptSource  # fetches the ``production`` prompt, at every job
    tracer: PostDraftTracer
    model: str  # the model PUBLISHER_PINS writes with, recorded on the post


class _SavedFrame(BaseModel):
    model_config = ConfigDict(extra="ignore")

    voiceover: str = ""


class _SavedScript(BaseModel):
    """Only the words spoken, read leniently: a script saved by an older scriptwriter version
    lacks later fields, and none of them matter here."""

    model_config = ConfigDict(extra="ignore")

    frames: list[_SavedFrame] = []
    narration: str = ""


@dataclass(frozen=True)
class _DraftToWrite:
    """The one draft a job writes: its video's brief, and the moment the draft was started
    (``PostRecord.updated_at`` when the job began). Every write of the job holds to that moment,
    so it can only ever change this draft."""

    brief_id: str
    started_at: datetime


@dataclass(frozen=True)
class _MaterialToWriteFrom:
    topic: str
    gated_brief: GatedBrief
    script_narration: str
    credits_line: str | None
    current_title: str  # the post's title now; it stays when the draft's own title is empty


class _ReadingFailedError(Exception):
    """Something the draft is written from can't be read; carries the plain reason."""

    def __init__(self, plain_reason: str) -> None:
        super().__init__(plain_reason)
        self.plain_reason = plain_reason


def write_board_post_draft(brief_id: str, deps: PostDraftJobDeps) -> None:
    """Write and save the draft of one video's post whose draft is ``writing``.

    Never raises: whatever goes wrong becomes the draft's plain-words failure reason.
    """
    try:
        draft_to_write = _find_draft_to_write(brief_id, deps)
    except Exception:
        logger.exception("post draft job for brief %s could not read its post", brief_id)
        return
    if draft_to_write is None:
        return
    try:
        _write_board_post_draft(draft_to_write, deps)
    except Exception:
        logger.exception("post draft job for brief %s crashed", brief_id)
        _fail(deps, draft_to_write, WENT_WRONG_REASON)


def _find_draft_to_write(brief_id: str, deps: PostDraftJobDeps) -> _DraftToWrite | None:
    """The draft this job writes, as it stands now. ``None`` when the brief has no post."""
    with deps.sessions() as session:
        post = get_post_for_brief(session, brief_id)
    if post is None:
        logger.error("post draft job: brief %s has no post", brief_id)
        return None
    return _DraftToWrite(brief_id=brief_id, started_at=post.updated_at)


def _write_board_post_draft(draft_to_write: _DraftToWrite, deps: PostDraftJobDeps) -> None:
    try:
        material = _read_material(draft_to_write.brief_id, deps)
    except _ReadingFailedError as reading_failed:
        _fail(deps, draft_to_write, reading_failed.plain_reason)
        return
    try:
        prompt = deps.prompts.get(WRITE_POST_PROMPT_NAME)
    except PromptUnavailableError as prompt_error:
        logger.error(
            "post draft job for brief %s: %s", draft_to_write.brief_id, prompt_error.error_detail()
        )
        reason = reason_for_the_card(prompt_error, PROMPT_UNREADABLE_REASON)
        _fail(deps, draft_to_write, reason)
        return
    with deps.sessions() as session:
        still_writing = record_draft_prompt_and_model(
            session,
            draft_to_write.brief_id,
            draft_started_at=draft_to_write.started_at,
            prompt_version=prompt.version,
            model=deps.model,
        )
    if not still_writing:
        return  # interrupted meanwhile (e.g. shutdown): nothing to write
    _write_and_save(draft_to_write, material, prompt, deps)


def _read_material(brief_id: str, deps: PostDraftJobDeps) -> _MaterialToWriteFrom:
    """The brief, the script's narration and the post's credits line, or ``_ReadingFailedError``."""
    with deps.sessions() as session:
        stored_brief = get_stored_brief_document(session, brief_id)
        script = get_script_for_brief(session, brief_id)
        post = get_post_for_brief(session, brief_id)
    if stored_brief is None or post is None:
        logger.error("post draft job: brief %s has no stored document or post", brief_id)
        raise _ReadingFailedError(BRIEF_UNREADABLE_REASON)
    gated_brief = _read_brief(brief_id, stored_brief)
    narration = _read_narration(brief_id, None if script is None else script.script)
    return _MaterialToWriteFrom(
        topic=stored_brief.topic,
        gated_brief=gated_brief,
        script_narration=narration,
        credits_line=post.credits_line,
        current_title=post.title,
    )


def _read_brief(brief_id: str, stored_brief: StoredBriefDocument) -> GatedBrief:
    try:
        return validate_brief(stored_brief.brief_json)
    except InvalidBriefError as brief_error:
        logger.error("post draft job: brief %s can't be read: %s", brief_id, brief_error)
        raise _ReadingFailedError(BRIEF_UNREADABLE_REASON) from None


def _read_narration(brief_id: str, stored_script: dict[str, object] | None) -> str:
    """What the narrator says: the frames' voiceovers joined, else the script's narration."""
    try:
        saved_script = _SavedScript.model_validate(stored_script)
    except ValidationError:
        logger.error("post draft job: the script of brief %s can't be read", brief_id)
        raise _ReadingFailedError(SCRIPT_UNREADABLE_REASON) from None
    voiceovers = [
        frame.voiceover.strip() for frame in saved_script.frames if frame.voiceover.strip()
    ]
    narration = " ".join(voiceovers) or saved_script.narration.strip()
    if not narration:
        logger.error("post draft job: the script of brief %s has no words", brief_id)
        raise _ReadingFailedError(SCRIPT_UNREADABLE_REASON)
    return narration


def _write_and_save(
    draft_to_write: _DraftToWrite,
    material: _MaterialToWriteFrom,
    prompt: FetchedPrompt,
    deps: PostDraftJobDeps,
) -> None:
    brief_id = draft_to_write.brief_id
    with (
        deps.tracer.trace_post_draft(
            brief_id=brief_id,
            topic=material.topic,
            prompt_version=prompt.version,
            model=deps.model,
        ) as trace,
        metered() as cost_meter,
    ):
        written_draft: WrittenPostDraft | None = None
        failure_reason: str | None = None
        try:
            written_draft = write_post_draft(
                material.gated_brief,
                material.script_narration,
                llm_client=deps.llm_client,
                prompt=prompt,
                credits_line=material.credits_line,
            )
        except LLMCallError as model_error:
            logger.error("post draft job for brief %s: %s", brief_id, model_error.error_detail())
            failure_reason = reason_for_post_model_error(model_error.kind)
        except Exception:
            logger.exception("post draft job for brief %s failed", brief_id)
            failure_reason = WENT_WRONG_REASON
        cost_usd = cost_meter.summary()["total"] or 0.0
        _report_to_trace(trace, written_draft, failure_reason)
        trace_id = trace.trace_id
    if written_draft is None:
        _fail(
            deps,
            draft_to_write,
            failure_reason or WENT_WRONG_REASON,
            cost_usd=cost_usd,
            langfuse_trace_id=trace_id,
        )
        return
    try:
        _save_finished_draft(deps, draft_to_write, material, written_draft, cost_usd, trace_id)
    except Exception:
        # The model was paid for, so the failed draft keeps its cost and trace.
        logger.exception("post draft job for brief %s could not save its draft", brief_id)
        _fail(
            deps,
            draft_to_write,
            WENT_WRONG_REASON,
            cost_usd=cost_usd,
            langfuse_trace_id=trace_id,
        )


def _save_finished_draft(
    deps: PostDraftJobDeps,
    draft_to_write: _DraftToWrite,
    material: _MaterialToWriteFrom,
    written_draft: WrittenPostDraft,
    cost_usd: float,
    langfuse_trace_id: str | None,
) -> None:
    with deps.sessions() as session:
        finish_draft(
            session,
            draft_to_write.brief_id,
            draft_started_at=draft_to_write.started_at,
            title=_title_to_save(written_draft.title, material),
            description=written_draft.description,
            numbers_to_check=written_draft.numbers_to_check,
            cost_usd=cost_usd,
            langfuse_trace_id=langfuse_trace_id,
        )


def _title_to_save(written_title: str, material: _MaterialToWriteFrom) -> str:
    """The draft's title; when clean-up left nothing of it, the post's current title, and when
    that is empty too, the topic's fallback title. A ready draft never has an empty title."""
    return written_title or material.current_title or fallback_post_title_from_topic(material.topic)


def _report_to_trace(
    trace: PostDraftTrace, draft: WrittenPostDraft | None, failure_reason: str | None
) -> None:
    if draft is None:
        trace.mark_error(failure_reason or WENT_WRONG_REASON)
        trace.set_output({"status": "failed", "reason": failure_reason})
        return
    trace.set_output(
        {
            "status": "ready",
            "title": draft.title,
            "description": draft.description,
            "numbers_to_check": list(draft.numbers_to_check),
        }
    )


def _fail(
    deps: PostDraftJobDeps,
    draft_to_write: _DraftToWrite,
    reason: str,
    *,
    cost_usd: float = 0.0,
    langfuse_trace_id: str | None = None,
) -> None:
    """Mark the draft failed; best effort, so a database outage is logged, never raised."""
    try:
        with deps.sessions() as session:
            fail_draft(
                session,
                draft_to_write.brief_id,
                reason=reason,
                cost_usd=cost_usd,
                langfuse_trace_id=langfuse_trace_id,
                draft_started_at=draft_to_write.started_at,
            )
    except Exception:
        logger.exception("could not mark the draft of brief %s failed", draft_to_write.brief_id)
