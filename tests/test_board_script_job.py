"""The board's script job: it writes one board brief's script and saves it, against the real test
database, with a fake model, prompt source and tracer (no network)."""

from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field, replace

import pytest
import sqlalchemy as sa
from pydantic import BaseModel
from sqlmodel import Session

from agents.research.pipeline.schemas import GatedBrief
from agents.scriptwriter.storyboard_markdown import build_storyboard_markdown
from core.board_script_job import (
    BRIEF_UNREADABLE_REASON,
    PROMPT_UNREADABLE_REASON,
    BoardScriptJobDeps,
    reason_for_model_error,
    write_board_script,
)
from core.config import SCRIPTWRITER_PINS
from core.costs import add_cost
from core.db.briefs_repo import complete_brief, create_running_brief
from core.db.connection import session_factory
from core.db.scripts_repo import (
    SCRIPT_INTERRUPTED_REASON,
    ScriptRecord,
    fail_script,
    get_script_for_brief,
)
from core.llm.client import LLMClient
from core.llm.errors import ErrorKind, LLMCallError, StepName
from core.local_prompt_source import LocalPromptSource
from core.model_error_reasons import WENT_WRONG_REASON
from core.prompt_store import (
    PROMPT_DIFFERS_REASON,
    FetchedPrompt,
    PromptDiffersFromRepositoryError,
    PromptUnavailableError,
)
from core.prompt_sync import REPOSITORY_PROMPTS_FOLDER
from core.tracing import JsonValue, LangfuseScriptTracer, NoopRunSpan, ScriptTrace
from tests.db.test_briefs_repo import PINS
from tests.local_prompt_mode import no_langfuse_in_this_process, settings_without_langfuse
from tests.scriptwriter.small_script_prompts import SCRIPT_PROMPT_PARTS
from tests.scriptwriter.test_brief_to_model_input import airplane_mode_brief
from tests.scriptwriter.test_write_script import make_script

PROMPTS_BY_NAME = {
    prompt.name: prompt
    for prompt in (
        SCRIPT_PROMPT_PARTS.rules,
        SCRIPT_PROMPT_PARTS.why_story,
        SCRIPT_PROMPT_PARTS.how_it_works_story,
    )
}


@dataclass
class FakeScriptwriterModel:
    """Answers with a script (costing 2 cents), or raises the error it was given."""

    error: Exception | None = None
    calls: list[str] = field(default_factory=list)

    def structured[T: BaseModel](
        self, step: StepName, *, system: str, user: str, schema: type[T]
    ) -> T:
        self.calls.append(user)
        add_cost("llm", 0.02)
        if self.error is not None:
            raise self.error
        return schema.model_validate(make_script().model_dump())


@dataclass
class FakePrompts:
    unavailable: bool = False
    differs: bool = False

    def get(self, name: str) -> FetchedPrompt:
        if self.differs:
            raise PromptDiffersFromRepositoryError(name)
        if self.unavailable:
            raise PromptUnavailableError(name, "NotFoundError 404")
        return PROMPTS_BY_NAME[name]


@dataclass
class RecordedTrace:
    brief_id: str
    prompt_version: int
    model: str
    output: JsonValue = None
    error: str | None = None


class RecordingTraceSpan(NoopRunSpan):
    def __init__(self, recorded: RecordedTrace) -> None:
        self._recorded = recorded

    @property
    def trace_id(self) -> str | None:
        return "trace-123"

    def set_output(self, output: JsonValue) -> None:
        self._recorded.output = output

    def mark_error(self, message: str) -> None:
        self._recorded.error = message


@dataclass
class RecordingScriptTracer:
    traces: list[RecordedTrace] = field(default_factory=list)

    def trace_script(
        self, *, brief_id: str, topic: str, prompt_version: int, model: str
    ) -> AbstractContextManager[ScriptTrace]:
        return self._open(brief_id, prompt_version, model)

    @contextmanager
    def _open(self, brief_id: str, prompt_version: int, model: str) -> Iterator[ScriptTrace]:
        recorded = RecordedTrace(brief_id, prompt_version, model)
        self.traces.append(recorded)
        yield RecordingTraceSpan(recorded)


@dataclass
class Job:
    deps: BoardScriptJobDeps
    model: FakeScriptwriterModel
    tracer: RecordingScriptTracer


@pytest.fixture
def job(session: Session, migrated_engine: sa.Engine) -> Job:
    model = FakeScriptwriterModel()
    tracer = RecordingScriptTracer()
    deps = BoardScriptJobDeps(
        sessions=session_factory(migrated_engine),
        llm_client=model,
        prompts=FakePrompts(),
        tracer=tracer,
        model="openai/gpt-6.2-sol",
    )
    return Job(deps, model, tracer)


def passed_board_brief(session: Session) -> str:
    """A passed board brief, saved as the pipeline saves it, so it has a writing script."""
    brief_id = create_running_brief(session, topic="airplane mode", origin="api", forced=False)
    complete_brief(
        session,
        brief_id,
        brief=GatedBrief.model_validate(airplane_mode_brief()),
        passed=True,
        verdicts=[],
        rulebook_version=1,
        pins=PINS,
    )
    return brief_id


def stored_script(session: Session, brief_id: str) -> ScriptRecord:
    script = get_script_for_brief(session, brief_id)
    assert script is not None
    return script


def test_writes_and_saves_the_script_with_what_made_it(session: Session, job: Job) -> None:
    brief_id = passed_board_brief(session)

    write_board_script(brief_id, job.deps)

    script = stored_script(session, brief_id)
    assert script.status == "ready"
    assert script.script == make_script().model_dump(mode="json")
    assert script.storyboard_markdown == build_storyboard_markdown(make_script())
    assert script.prompt_name == "scriptwriter/script_rules v4 + scriptwriter/why_story"
    assert script.prompt_version == 2
    assert script.model == "openai/gpt-6.2-sol"
    assert script.cost_usd is not None
    assert float(script.cost_usd) == pytest.approx(0.02)
    assert script.duration_seconds is not None
    assert script.langfuse_trace_id == "trace-123"
    assert len(job.model.calls) == 1
    assert "<brief>" in job.model.calls[0]


def test_one_trace_per_script_with_its_prompt_version_and_model(session: Session, job: Job) -> None:
    brief_id = passed_board_brief(session)

    write_board_script(brief_id, job.deps)

    [trace] = job.tracer.traces
    assert (trace.brief_id, trace.prompt_version, trace.model) == (
        brief_id,
        2,
        "openai/gpt-6.2-sol",
    )
    assert trace.error is None
    assert isinstance(trace.output, dict)
    assert trace.output["status"] == "ready"


def test_a_prompt_that_cannot_be_read_fails_only_this_script(session: Session, job: Job) -> None:
    brief_id = passed_board_brief(session)
    deps = BoardScriptJobDeps(
        sessions=job.deps.sessions,
        llm_client=job.model,
        prompts=FakePrompts(unavailable=True),
        tracer=job.tracer,
        model="m",
    )

    write_board_script(brief_id, deps)

    script = stored_script(session, brief_id)
    assert (script.status, script.failure_reason) == ("failed", PROMPT_UNREADABLE_REASON)
    assert job.model.calls == []
    assert PROMPT_UNREADABLE_REASON == "The scriptwriter prompt couldn't be read"


def test_a_prompt_that_was_not_uploaded_says_so_and_pays_for_nothing(
    session: Session, job: Job
) -> None:
    brief_id = passed_board_brief(session)

    write_board_script(brief_id, replace(job.deps, prompts=FakePrompts(differs=True)))

    script = stored_script(session, brief_id)
    assert (script.status, script.failure_reason) == ("failed", PROMPT_DIFFERS_REASON)
    assert job.model.calls == []


def test_a_failed_model_call_fails_the_script_in_plain_words(session: Session, job: Job) -> None:
    brief_id = passed_board_brief(session)
    job.model.error = LLMCallError("write_script", "timeout", "request timed out")

    write_board_script(brief_id, job.deps)

    script = stored_script(session, brief_id)
    assert script.status == "failed"
    assert script.failure_reason == reason_for_model_error("timeout")
    assert "openrouter" not in (script.failure_reason or "")
    assert script.cost_usd is not None  # the attempt was paid for
    assert script.langfuse_trace_id == "trace-123"
    [trace] = job.tracer.traces
    assert trace.error is not None


def test_an_unexpected_error_fails_the_script_with_something_went_wrong(
    session: Session, job: Job
) -> None:
    brief_id = passed_board_brief(session)
    job.model.error = KeyError("secret detail")

    write_board_script(brief_id, job.deps)

    assert stored_script(session, brief_id).failure_reason == WENT_WRONG_REASON


def test_an_unreadable_brief_fails_before_any_model_call(session: Session, job: Job) -> None:
    brief_id = passed_board_brief(session)
    session.execute(
        sa.text("UPDATE briefs SET brief = '{\"topic\": 1}' WHERE id = :id"), {"id": brief_id}
    )
    session.commit()

    write_board_script(brief_id, job.deps)

    assert stored_script(session, brief_id).failure_reason == BRIEF_UNREADABLE_REASON
    assert job.model.calls == []


def test_a_script_no_longer_writing_is_left_alone(session: Session, job: Job) -> None:
    brief_id = passed_board_brief(session)
    fail_script(session, brief_id, reason=SCRIPT_INTERRUPTED_REASON)  # e.g. shutdown

    write_board_script(brief_id, job.deps)

    script = stored_script(session, brief_id)
    assert (script.status, script.failure_reason) == ("failed", SCRIPT_INTERRUPTED_REASON)
    assert job.model.calls == []


@pytest.mark.parametrize(
    "kind",
    ["http", "timeout", "credits", "auth", "bad_request", "provider_error", "truncated",
     "refusal", "empty", "schema"],
)  # fmt: skip
def test_every_model_error_has_a_plain_reason(kind: ErrorKind) -> None:
    reason = reason_for_model_error(kind)
    assert reason
    assert "_" not in reason


def test_without_langfuse_the_script_is_saved_with_no_trace_id(
    session: Session, job: Job, monkeypatch: pytest.MonkeyPatch
) -> None:
    brief_id = passed_board_brief(session)

    with no_langfuse_in_this_process(monkeypatch):
        llm = LLMClient(settings_without_langfuse(), SCRIPTWRITER_PINS)
        tracer = LangfuseScriptTracer(llm.langfuse)
        prompts = LocalPromptSource(REPOSITORY_PROMPTS_FOLDER)
        write_board_script(brief_id, replace(job.deps, tracer=tracer, prompts=prompts))

    script = stored_script(session, brief_id)
    assert (script.status, script.prompt_version) == ("ready", 0)
    assert script.langfuse_trace_id is None
