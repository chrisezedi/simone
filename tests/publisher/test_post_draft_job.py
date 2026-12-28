"""The post draft job: it writes one video's title and description and saves them, against the
real test database, with a fake model, prompt source and tracer (no network)."""

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field, replace

import pytest
import sqlalchemy as sa
from pydantic import BaseModel
from sqlmodel import Session

from agents.publisher.post_draft_form import PostDraftForm
from agents.publisher.post_draft_job import (
    BRIEF_UNREADABLE_REASON,
    PROMPT_UNREADABLE_REASON,
    SCRIPT_UNREADABLE_REASON,
    PostDraftJobDeps,
    reason_for_post_model_error,
    write_board_post_draft,
)
from core.config import PUBLISHER_PINS
from core.costs import add_cost
from core.db.connection import session_factory
from core.db.posts_repo import (
    DRAFT_INTERRUPTED_REASON,
    PostRecord,
    edit_post,
    get_post_for_brief,
    interrupt_writing_draft_for_brief,
    start_another_draft,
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
from core.tracing import JsonValue, LangfusePostDraftTracer, NoopRunSpan, PostDraftTrace
from tests.db.test_posts_repo import make_post
from tests.local_prompt_mode import no_langfuse_in_this_process, settings_without_langfuse

PROMPT = FetchedPrompt(name="publisher/write_post", version=5, text="You write post text.")
CREDITS_LINE = "Photos edited, credited on screen. Licences: https://creativecommons.org/by/4.0/"


@dataclass
class FakePostModel:
    """Answers with the next scripted draft (costing 1 cent), or raises the error it was given."""

    replies: list[PostDraftForm] = field(
        default_factory=lambda: [
            PostDraftForm(title="Why cats purr", description="Cats purr to talk.")
        ]
    )
    error: Exception | None = None
    calls: list[str] = field(default_factory=list)
    while_answering: Callable[[], None] | None = None  # runs in the middle of the model's call

    def structured[T: BaseModel](
        self, step: StepName, *, system: str, user: str, schema: type[T]
    ) -> T:
        self.calls.append(user)
        add_cost("llm", 0.01)
        if self.while_answering is not None:
            self.while_answering()
        if self.error is not None:
            raise self.error
        reply = self.replies[min(len(self.calls), len(self.replies)) - 1]
        return schema.model_validate(reply.model_dump())


@dataclass
class FakePrompts:
    unavailable: bool = False
    differs: bool = False

    def get(self, name: str) -> FetchedPrompt:
        if self.differs:
            raise PromptDiffersFromRepositoryError(name)
        if self.unavailable:
            raise PromptUnavailableError(name, "NotFoundError 404")
        return PROMPT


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
        return "trace-post-1"

    def set_output(self, output: JsonValue) -> None:
        self._recorded.output = output

    def mark_error(self, message: str) -> None:
        self._recorded.error = message


@dataclass
class RecordingPostDraftTracer:
    traces: list[RecordedTrace] = field(default_factory=list)

    def trace_post_draft(
        self, *, brief_id: str, topic: str, prompt_version: int, model: str
    ) -> AbstractContextManager[PostDraftTrace]:
        return self._open(brief_id, prompt_version, model)

    @contextmanager
    def _open(self, brief_id: str, prompt_version: int, model: str) -> Iterator[PostDraftTrace]:
        recorded = RecordedTrace(brief_id, prompt_version, model)
        self.traces.append(recorded)
        yield RecordingTraceSpan(recorded)


@dataclass
class Job:
    deps: PostDraftJobDeps
    model: FakePostModel
    tracer: RecordingPostDraftTracer


@pytest.fixture
def job(session: Session, migrated_engine: sa.Engine) -> Job:
    model = FakePostModel()
    tracer = RecordingPostDraftTracer()
    deps = PostDraftJobDeps(
        sessions=session_factory(migrated_engine),
        llm_client=model,
        prompts=FakePrompts(),
        tracer=tracer,
        model="openai/gpt-6.2-sol",
    )
    return Job(deps, model, tracer)


def stored_post(session: Session, brief_id: str) -> PostRecord:
    session.rollback()
    post = get_post_for_brief(session, brief_id)
    assert post is not None
    return post


def test_writes_and_saves_the_draft_with_what_made_it(session: Session, job: Job) -> None:
    brief_id = make_post(session, credits_line=CREDITS_LINE, has_ai_content=True)

    write_board_post_draft(brief_id, job.deps)

    post = stored_post(session, brief_id)
    assert post.draft_status == "ready"
    assert (post.title, post.description) == ("Why cats purr", "Cats purr to talk.")
    assert (post.prompt_version, post.model) == (5, "openai/gpt-6.2-sol")
    assert float(post.draft_cost_usd) == pytest.approx(0.01)
    assert post.langfuse_trace_id == "trace-post-1"
    assert post.credits_line == CREDITS_LINE
    assert post.has_ai_content is True
    [model_input] = job.model.calls
    assert "<material>" in model_input
    assert "Hi" in model_input  # the script's narration


def test_the_narration_the_model_reads_is_the_scripts_voiceover(session: Session, job: Job) -> None:
    brief_id = make_post(session)

    write_board_post_draft(brief_id, job.deps)

    assert '"script_narration": "Hi"' in job.model.calls[0]


def test_one_trace_per_draft_with_its_prompt_version_and_model(session: Session, job: Job) -> None:
    brief_id = make_post(session)

    write_board_post_draft(brief_id, job.deps)

    [trace] = job.tracer.traces
    assert (trace.brief_id, trace.prompt_version, trace.model) == (
        brief_id,
        5,
        "openai/gpt-6.2-sol",
    )
    assert trace.error is None
    assert isinstance(trace.output, dict)
    assert trace.output["status"] == "ready"


def test_numbers_the_material_lacks_are_saved_for_the_owner_to_check(
    session: Session, job: Job
) -> None:
    brief_id = make_post(session)
    job.model.replies = [PostDraftForm(title="Why cats purr", description="Cats purr 987 times.")]

    write_board_post_draft(brief_id, job.deps)

    post = stored_post(session, brief_id)
    assert post.draft_status == "ready"
    assert post.numbers_to_check == ["987"]
    assert len(job.model.calls) == 2  # the one rewrite
    assert float(post.draft_cost_usd) == pytest.approx(0.02)


def test_the_description_leaves_room_for_the_credits_line(session: Session, job: Job) -> None:
    brief_id = make_post(session, credits_line=CREDITS_LINE)
    job.model.replies = [PostDraftForm(title="Cats", description="Cats purr. " * 1000)]

    write_board_post_draft(brief_id, job.deps)

    post = stored_post(session, brief_id)
    assert len(post.description) + len("\n\n") + len(CREDITS_LINE) <= 5000


def test_a_prompt_that_cannot_be_read_fails_only_this_draft(session: Session, job: Job) -> None:
    brief_id = make_post(session)
    deps = PostDraftJobDeps(
        sessions=job.deps.sessions,
        llm_client=job.model,
        prompts=FakePrompts(unavailable=True),
        tracer=job.tracer,
        model="m",
    )

    write_board_post_draft(brief_id, deps)

    post = stored_post(session, brief_id)
    assert (post.draft_status, post.draft_failure_reason) == ("failed", PROMPT_UNREADABLE_REASON)
    assert job.model.calls == []
    assert PROMPT_UNREADABLE_REASON == "The post-writing prompt couldn't be read"


def test_a_prompt_that_was_not_uploaded_says_so_and_pays_for_nothing(
    session: Session, job: Job
) -> None:
    brief_id = make_post(session)

    write_board_post_draft(brief_id, replace(job.deps, prompts=FakePrompts(differs=True)))

    post = stored_post(session, brief_id)
    assert (post.draft_status, post.draft_failure_reason) == ("failed", PROMPT_DIFFERS_REASON)
    assert job.model.calls == []


def test_a_failed_model_call_fails_the_draft_in_plain_words_and_keeps_the_fallback_text(
    session: Session, job: Job
) -> None:
    brief_id = make_post(session, "why cats", credits_line=CREDITS_LINE)
    job.model.error = LLMCallError("write_post", "timeout", "request timed out")

    write_board_post_draft(brief_id, job.deps)

    post = stored_post(session, brief_id)
    assert post.draft_status == "failed"
    assert post.draft_failure_reason == reason_for_post_model_error("timeout")
    assert "openrouter" not in (post.draft_failure_reason or "").lower()
    assert (post.title, post.description) == ("why cats", "")
    assert post.credits_line == CREDITS_LINE
    assert float(post.draft_cost_usd) == pytest.approx(0.01)  # the attempt was paid for
    assert post.langfuse_trace_id == "trace-post-1"
    [trace] = job.tracer.traces
    assert trace.error is not None


def test_an_unexpected_error_fails_the_draft_with_something_went_wrong(
    session: Session, job: Job
) -> None:
    brief_id = make_post(session)
    job.model.error = KeyError("secret detail")

    write_board_post_draft(brief_id, job.deps)

    post = stored_post(session, brief_id)
    assert post.draft_failure_reason == WENT_WRONG_REASON
    assert "secret detail" not in (post.draft_failure_reason or "")


def test_an_unreadable_brief_fails_before_any_model_call(session: Session, job: Job) -> None:
    brief_id = make_post(session)
    session.execute(
        sa.text("UPDATE briefs SET brief = '{\"topic\": 1}' WHERE id = :id"), {"id": brief_id}
    )
    session.commit()

    write_board_post_draft(brief_id, job.deps)

    assert stored_post(session, brief_id).draft_failure_reason == BRIEF_UNREADABLE_REASON
    assert job.model.calls == []


def test_a_script_that_cannot_be_read_fails_before_any_model_call(
    session: Session, job: Job
) -> None:
    brief_id = make_post(session)
    session.execute(
        sa.text("UPDATE scripts SET script = '[1]'::jsonb WHERE brief_id = :id"), {"id": brief_id}
    )
    session.commit()

    write_board_post_draft(brief_id, job.deps)

    assert stored_post(session, brief_id).draft_failure_reason == SCRIPT_UNREADABLE_REASON
    assert job.model.calls == []


def test_a_draft_no_longer_writing_is_left_alone(session: Session, job: Job) -> None:
    brief_id = make_post(session)
    assert interrupt_writing_draft_for_brief(session, brief_id)  # e.g. shutdown

    write_board_post_draft(brief_id, job.deps)

    post = stored_post(session, brief_id)
    assert (post.draft_status, post.draft_failure_reason) == ("failed", DRAFT_INTERRUPTED_REASON)
    assert job.model.calls == []


# --- a title that is empty after clean-up ---------------------------------------------------


@pytest.mark.parametrize("model_title", ["<>", "#lions #tigers", "  ", "\x00"])
def test_a_title_that_cleans_up_to_nothing_keeps_the_posts_current_title(
    session: Session, job: Job, model_title: str
) -> None:
    brief_id = make_post(session, "why cats")
    job.model.replies = [PostDraftForm(title=model_title, description="Cats purr to talk.")]

    write_board_post_draft(brief_id, job.deps)

    post = stored_post(session, brief_id)
    assert post.draft_status == "ready"
    assert post.title == "why cats"
    assert post.description == "Cats purr to talk."


def test_an_empty_title_after_clean_up_keeps_the_owners_edited_title_on_write_again(
    session: Session, job: Job
) -> None:
    brief_id = make_post(session, "why cats")
    write_board_post_draft(brief_id, job.deps)
    assert edit_post(session, brief_id, title="My own title") == "saved"
    assert start_another_draft(session, brief_id, replace_owner_edits=True) == "started"
    job.model.replies = [PostDraftForm(title="<>", description="A second description.")]

    write_board_post_draft(brief_id, job.deps)

    post = stored_post(session, brief_id)
    assert (post.draft_status, post.title) == ("ready", "My own title")


def test_an_empty_title_after_clean_up_with_no_current_title_uses_the_topics_fallback(
    session: Session, job: Job
) -> None:
    brief_id = make_post(session, "How #MeToo changed Hollywood")
    session.execute(sa.text("UPDATE posts SET title = ''"))
    session.commit()
    job.model.replies = [PostDraftForm(title="<>", description="Cats purr to talk.")]

    write_board_post_draft(brief_id, job.deps)

    post = stored_post(session, brief_id)
    assert post.draft_status == "ready"
    assert post.title == "How #MeToo changed Hollywood"


# --- a finished draft that can't be saved ----------------------------------------------------


def test_a_finished_draft_that_cannot_be_saved_fails_the_draft_and_keeps_the_cost_and_trace(
    session: Session, job: Job, monkeypatch: pytest.MonkeyPatch
) -> None:
    brief_id = make_post(session)

    def refuse_to_save(*arguments: object, **keywords: object) -> bool:
        raise sa.exc.OperationalError("INSERT", {}, Exception("connection dropped"))

    monkeypatch.setattr("agents.publisher.post_draft_job.finish_draft", refuse_to_save)

    write_board_post_draft(brief_id, job.deps)

    post = stored_post(session, brief_id)
    assert (post.draft_status, post.draft_failure_reason) == ("failed", WENT_WRONG_REASON)
    assert float(post.draft_cost_usd) == pytest.approx(0.01)
    assert post.langfuse_trace_id == "trace-post-1"
    assert "connection dropped" not in (post.draft_failure_reason or "")


# --- an old draft's job finishing after a newer draft started --------------------------------


def start_a_newer_draft(session: Session, job: Job, brief_id: str) -> Callable[[], None]:
    """What happens to the post while the model is still answering: the first draft is cut off
    (shutdown), and the owner presses Write again."""

    def interrupt_and_write_again() -> None:
        with job.deps.sessions() as other:
            assert interrupt_writing_draft_for_brief(other, brief_id)
            assert start_another_draft(other, brief_id, replace_owner_edits=True) == "started"

    return interrupt_and_write_again


def test_an_old_drafts_job_cannot_save_into_a_newer_draft(session: Session, job: Job) -> None:
    brief_id = make_post(session, "why cats")
    job.model.while_answering = start_a_newer_draft(session, job, brief_id)

    write_board_post_draft(brief_id, job.deps)

    post = stored_post(session, brief_id)
    assert post.draft_status == "writing"  # the newer draft is still waiting for its own job
    assert (post.title, post.description) == ("why cats", "")
    assert post.draft_cost_usd == 0
    assert post.langfuse_trace_id is None


def test_an_old_drafts_job_that_fails_cannot_fail_a_newer_draft(session: Session, job: Job) -> None:
    brief_id = make_post(session, "why cats")
    job.model.while_answering = start_a_newer_draft(session, job, brief_id)
    job.model.error = LLMCallError("write_post", "timeout", "request timed out")

    write_board_post_draft(brief_id, job.deps)

    post = stored_post(session, brief_id)
    assert (post.draft_status, post.draft_failure_reason) == ("writing", None)
    assert post.draft_cost_usd == 0


@pytest.mark.parametrize(
    "kind",
    ["http", "timeout", "credits", "auth", "bad_request", "provider_error", "truncated",
     "refusal", "empty", "schema"],
)  # fmt: skip
def test_every_model_error_has_a_plain_reason_about_the_post(kind: ErrorKind) -> None:
    reason = reason_for_post_model_error(kind)
    assert reason
    assert "_" not in reason
    assert "script" not in reason.lower()


def test_without_langfuse_the_draft_is_saved_with_no_trace_id(
    session: Session, job: Job, monkeypatch: pytest.MonkeyPatch
) -> None:
    brief_id = make_post(session, credits_line=CREDITS_LINE, has_ai_content=True)

    with no_langfuse_in_this_process(monkeypatch):
        llm = LLMClient(settings_without_langfuse(), PUBLISHER_PINS)
        tracer = LangfusePostDraftTracer(llm.langfuse)
        prompts = LocalPromptSource(REPOSITORY_PROMPTS_FOLDER)
        write_board_post_draft(brief_id, replace(job.deps, tracer=tracer, prompts=prompts))

    post = stored_post(session, brief_id)
    assert (post.draft_status, post.prompt_version) == ("ready", 0)
    assert post.langfuse_trace_id is None
