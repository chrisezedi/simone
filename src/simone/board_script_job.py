"""The board's script job: write the script for one passed board brief and save it (ADR 0039).

Where it sits: a board brief passes research -> its ``writing`` script row is saved with it ->
the server submits this job to the research pool -> **the job** writes the script with the
scriptwriter's own code -> the card moves to "Script ready".

What one job does, in order:
1. reads the brief exactly as stored (JSON data, never a ``GatedBrief``);
2. fetches the ``production`` scriptwriter prompt (a failed fetch fails only this script);
3. records the prompt version and model on the script row;
4. calls ``write_script_for_brief`` (unchanged) inside one Langfuse trace, counting its cost;
5. saves the script and its storyboard, or marks it failed with a plain-words reason.

The raw error goes to the server log; the card only ever shows the plain reason. Every write is
guarded on the script still being ``writing``, so a job cut off by shutdown changes nothing.
"""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from scriptwriter.brief_to_model_input import InvalidBriefError
from scriptwriter.write_script import (
    WRITE_SCRIPT_PROMPT_NAME,
    ScriptOutput,
    ScriptwriterLLMClient,
    write_script_for_brief,
)
from simone.costs import metered
from simone.db.briefs_repo import StoredBriefDocument, get_stored_brief_document
from simone.db.connection import SessionFactory
from simone.db.scripts_repo import fail_script, finish_script, record_script_prompt_and_model
from simone.llm.errors import ErrorKind, LLMCallError
from simone.pipeline.prompt_store import FetchedPrompt, PromptUnavailableError
from simone.tracing import ScriptTrace, ScriptTracer

logger = logging.getLogger(__name__)

# The plain-words reasons a failed script shows on its card, under "Couldn't write the script".
BRIEF_UNREADABLE_REASON = "The brief couldn't be read"
PROMPT_UNREADABLE_REASON = "The scriptwriter prompt couldn't be read"
WENT_WRONG_REASON = "Something went wrong"
_REASON_BY_MODEL_ERROR: dict[ErrorKind, str] = {
    "http": "The writing model's service didn't answer",
    "timeout": "The writing model took too long to answer",
    "provider_error": "The writing model's service had an error",
    "empty": "The writing model gave an empty answer",
    "credits": "OpenRouter is out of credits",
    "auth": "OpenRouter refused the key",
    "bad_request": "The writing model refused the request",
    "truncated": "The script was longer than the model may write",
    "refusal": "The writing model refused to write it",
    "schema": "The writing model's answer didn't fit the script form",
}


def reason_for_model_error(kind: ErrorKind) -> str:
    """The plain-words reason for a failed model call."""
    return _REASON_BY_MODEL_ERROR.get(kind, WENT_WRONG_REASON)


class ProductionPromptSource(Protocol):
    """Fetches the ``production`` version of a prompt (``LangfusePromptSource`` does)."""

    def get(self, name: str) -> FetchedPrompt: ...


@dataclass(frozen=True)
class BoardScriptJobDeps:
    """Everything a script job uses. The server builds it once; tests pass fakes."""

    sessions: SessionFactory
    llm_client: ScriptwriterLLMClient  # an LLMClient built with SCRIPTWRITER_PINS
    prompts: ProductionPromptSource  # fetches the ``production`` prompt, at every job
    tracer: ScriptTracer
    model: str  # the model SCRIPTWRITER_PINS writes with, recorded on the script
    clock: Callable[[], float] = time.monotonic


def write_board_script(brief_id: str, deps: BoardScriptJobDeps) -> None:
    """Write and save the script of one board brief whose script row is ``writing``.

    Never raises: whatever goes wrong becomes the script's plain-words failure reason.
    """
    try:
        _write_board_script(brief_id, deps)
    except Exception:
        logger.exception("script job for brief %s crashed", brief_id)
        _fail(deps, brief_id, WENT_WRONG_REASON)


def _write_board_script(brief_id: str, deps: BoardScriptJobDeps) -> None:
    with deps.sessions() as session:
        stored_brief = get_stored_brief_document(session, brief_id)
    if stored_brief is None:
        logger.error("script job: brief %s has no stored document", brief_id)
        _fail(deps, brief_id, BRIEF_UNREADABLE_REASON)
        return
    try:
        prompt = deps.prompts.get(WRITE_SCRIPT_PROMPT_NAME)
    except PromptUnavailableError as prompt_error:
        logger.error("script job for brief %s: %s", brief_id, prompt_error.error_detail())
        _fail(deps, brief_id, PROMPT_UNREADABLE_REASON)
        return
    with deps.sessions() as session:
        still_writing = record_script_prompt_and_model(
            session, brief_id, prompt_version=prompt.version, model=deps.model
        )
    if not still_writing:
        return  # failed meanwhile (e.g. shutdown): nothing to write
    _write_and_save(brief_id, stored_brief, prompt, deps)


def _write_and_save(
    brief_id: str,
    stored_brief: StoredBriefDocument,
    prompt: FetchedPrompt,
    deps: BoardScriptJobDeps,
) -> None:
    with (
        deps.tracer.trace_script(
            brief_id=brief_id,
            topic=stored_brief.topic,
            prompt_version=prompt.version,
            model=deps.model,
        ) as trace,
        metered() as cost_meter,
    ):
        started = deps.clock()
        output: ScriptOutput | None = None
        failure_reason: str | None = None
        try:
            output = write_script_for_brief(
                stored_brief.brief_json, llm_client=deps.llm_client, prompt=prompt
            )
        except InvalidBriefError as brief_error:
            logger.error("script job: brief %s can't be read: %s", brief_id, brief_error)
            failure_reason = BRIEF_UNREADABLE_REASON
        except LLMCallError as model_error:
            logger.error("script job for brief %s: %s", brief_id, model_error.error_detail())
            failure_reason = reason_for_model_error(model_error.kind)
        except Exception:
            logger.exception("script job for brief %s failed", brief_id)
            failure_reason = WENT_WRONG_REASON
        duration_seconds = deps.clock() - started
        cost_usd = cost_meter.summary()["total"]
        _report_to_trace(trace, output, failure_reason)
        trace_id = trace.trace_id
    with deps.sessions() as session:
        if output is not None:
            finish_script(
                session,
                brief_id,
                script=output.script.model_dump(mode="json"),
                storyboard_markdown=output.storyboard_markdown,
                cost_usd=cost_usd,
                duration_seconds=duration_seconds,
                langfuse_trace_id=trace_id,
            )
        else:
            fail_script(
                session,
                brief_id,
                reason=failure_reason or WENT_WRONG_REASON,
                cost_usd=cost_usd,
                duration_seconds=duration_seconds,
                langfuse_trace_id=trace_id,
            )


def _report_to_trace(
    trace: ScriptTrace, output: ScriptOutput | None, failure_reason: str | None
) -> None:
    if output is None:
        trace.mark_error(failure_reason or WENT_WRONG_REASON)
        trace.set_output({"status": "failed", "reason": failure_reason})
        return
    trace.set_output(
        {
            "status": "ready",
            "script": output.script.model_dump(mode="json"),
            "storyboard_markdown": output.storyboard_markdown,
        }
    )


def _fail(deps: BoardScriptJobDeps, brief_id: str, reason: str) -> None:
    """Mark the script failed; best effort, so a database outage is logged, never raised."""
    try:
        with deps.sessions() as session:
            fail_script(session, brief_id, reason=reason)
    except Exception:
        logger.exception("could not mark the script of brief %s failed", brief_id)
