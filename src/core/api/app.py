"""The HTTP API. ``create_app`` takes its dependencies so tests control what runs in the background.

Start it (localhost only)::

    uv run --env-file .env simone
"""

import logging
import re
import threading
from collections.abc import AsyncIterator, Callable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from langfuse import Langfuse
from sqlalchemy.exc import IntegrityError
from starlette.exceptions import HTTPException as StarletteHTTPException

from agents.publisher.instagram_connection import InstagramConnection
from agents.publisher.post_draft_job import PostDraftJobDeps, write_board_post_draft
from agents.publisher.post_to_instagram_job import (
    STOPPED_BEFORE_PUBLISHING,
    STOPPED_WHILE_PUBLISHING,
    InstagramPostingOrder,
    post_to_instagram,
    reason_when_stopped,
)
from agents.publisher.post_to_youtube_job import (
    STOPPED_BEFORE_SENDING_TO_YOUTUBE,
    STOPPED_WHILE_POSTING_TO_YOUTUBE,
    YouTubePostingOrder,
    post_to_youtube,
    reason_with_earlier_warning,
)
from agents.publisher.save_posting_result import save_posting_failure
from agents.publisher.temporary_video_link import choose_link_opener
from agents.research.pipeline.gate import GateFactory, GateJudges
from agents.research.pipeline.jev import JevClient
from agents.research.pipeline.run import PipelineRunner, make_runner
from agents.research.pipeline.run_context import PipelineDeps
from agents.research.search.exa_search import ExaSearch
from agents.video.board_video_job import BoardVideoJobDeps, make_board_video
from agents.video.cards.card_video_services import connect_card_services
from agents.video.cards.cover_picture import load_or_make_cover_picture
from agents.video.cards.make_card_video_job import CARD_FOLDER_NAME
from agents.video.video_tools_check import check_tools_for
from core.agent_prompt_warning import warn_if_agent_prompt_differs
from core.api.board_only_requests import board_only_guard
from core.api.card import CardOut, card_for
from core.api.connected_accounts_routes import (
    BOARD_ADDRESS_NEEDED,
    LOGIN_PATH,
    ConnectedAccountsDependencies,
    add_connected_accounts_routes,
)
from core.api.models import (
    INVALID_NOTE_REQUEST,
    NOTE_TOO_LONG,
    RETRY_RESEARCH_REFUSALS,
    SCRIPT_REFUSALS,
    TOPIC_ERROR,
    VIDEO_REFUSALS,
    VIDEO_STOP_REFUSALS,
    BriefListOut,
    BriefOut,
    BriefSummaryOut,
    CreateBriefRequest,
    CreateBriefResponse,
    ErrorOut,
    MakeVideoResponse,
    OwnerNoteRequest,
    StopVideoResponse,
    WriteScriptResponse,
)
from core.api.post_routes import add_post_routes, plain_sentence_for_unreadable_post_request
from core.api.secret_free_logs import install_secret_free_logs
from core.api.show_in_folder import (
    CANNOT_OPEN_VIDEO_FILE,
    FINDER_FAILED,
    MOVED_OR_DELETED,
    NOT_ON_A_MAC,
    RevealFailedError,
    can_reveal_in_finder,
    reveal_in_finder,
)
from core.api.video_lane import VideoJob, VideoLane
from core.board_script_job import BoardScriptJobDeps, write_board_script
from core.config import (
    JUDGE_PINS,
    PINS,
    PUBLISHER_PINS,
    SCRIPTWRITER_PINS,
    ConfigError,
    Settings,
    load_settings,
    load_settings_from_env,
)
from core.db.briefs_repo import (
    INTERRUPTED,
    Origin,
    Status,
    create_running_brief,
    finish_brief,
    get_brief,
    get_source_urls,
    interrupt_running_api_briefs,
    list_briefs,
    move_brief_to_issues,
    retry_failed_research,
    save_owner_note,
)
from core.db.connection import SessionFactory, make_engine, session_factory
from core.db.post_deliveries_repo import PostingTry, record_stopped_postings
from core.db.posts_repo import (
    fail_draft,
    interrupt_writing_draft_for_brief,
    interrupt_writing_drafts,
)
from core.db.scripts_repo import (
    SCRIPT_INTERRUPTED_REASON,
    fail_script,
    get_script_for_brief,
    has_writing_script,
    interrupt_writing_scripts,
    start_script_on_request,
)
from core.db.videos_repo import (
    VIDEO_INTERRUPTED_REASON,
    fail_video,
    get_video_for_brief,
    interrupt_unfinished_videos,
    request_video_stop,
    start_video_on_request,
)
from core.finished_video_store import (
    FinishedVideoStore,
    LocalFolderVideoStore,
    VideoFileUnavailableError,
)
from core.llm.client import LLMClient
from core.model_error_reasons import WENT_WRONG_REASON
from core.prompt_source_choice import choose_prompt_source
from core.prompt_store import FetchedPrompt, PromptFetcher
from core.prompt_sync import PUBLISHER_AGENT_NAME, SCRIPTWRITER_AGENT_NAME
from core.tracing import LangfusePostDraftTracer, LangfuseScriptTracer, LangfuseTracer

logger = logging.getLogger(__name__)

# The only addresses Simone answers to (any port). It never runs for other computers.
NAMES_OF_THIS_COMPUTER = ("localhost", "127.0.0.1")
NO_COVER_PICTURE = "This video has no cover picture"
COVER_MAY_BE_KEPT_FOR_AN_HOUR = {"Cache-Control": "private, max-age=3600"}

# At shutdown the running video is told to stop and given this long; it ends sooner (the render
# is killed at once, a chapter stream ends between chapters), and is otherwise marked Interrupted.
VIDEO_SHUTDOWN_WAIT_SECONDS = 10.0


def _error(status_code: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"error": message})


def _validation_message(exc: RequestValidationError) -> str:
    """Map a FastAPI validation failure to one ``{"error": ...}`` message."""
    for detail in exc.errors():
        loc = detail["loc"]
        if loc and loc[0] == "body":
            # The contract has one 400 body, whatever is wrong with the body.
            return TOPIC_ERROR
        if loc:
            return f"invalid query parameter: {loc[-1]}"
    return "invalid request"


_NOTE_PATH = re.compile(r"^/briefs/[^/]+/note$")


def _plain_sentence_for_unreadable_note(exc: RequestValidationError) -> str:
    """Why a card's note couldn't be saved: too long, or the body wasn't a note at all."""
    if any(detail["type"] == "string_too_long" for detail in exc.errors()):
        return NOTE_TOO_LONG
    return INVALID_NOTE_REQUEST


async def _on_validation_error(request: Request, exc: Exception) -> JSONResponse:
    if isinstance(exc, RequestValidationError):
        if request.url.path == LOGIN_PATH:
            return _error(400, BOARD_ADDRESS_NEEDED)
        if _NOTE_PATH.match(request.url.path):
            return _error(400, _plain_sentence_for_unreadable_note(exc))
        post_button_sentence = plain_sentence_for_unreadable_post_request(request.url.path)
        if post_button_sentence is not None:
            return _error(400, post_button_sentence)
        return _error(400, _validation_message(exc))
    return _error(400, "invalid request")


async def _on_http_error(request: Request, exc: Exception) -> JSONResponse:
    del request
    if isinstance(exc, StarletteHTTPException):
        return _error(exc.status_code, str(exc.detail))
    return _error(500, "internal error")


async def _on_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    del request
    logger.error("unhandled error in a request", exc_info=exc)
    return _error(500, "internal error")  # never the exception text


# FastAPI documents a 422 on every route that takes input, but this server never sends one: every
# validation failure is a 400 ``{"error": ...}`` (``_on_validation_error``).
_UNUSED_SCHEMAS = ("HTTPValidationError", "ValidationError")


def _drop_validation_422(document: dict[str, object]) -> None:
    """Remove the never-sent 422 from every operation, and the schemas only it referenced."""
    paths = document.get("paths")
    if isinstance(paths, dict):
        for operations in paths.values():
            if not isinstance(operations, dict):
                continue
            for operation in operations.values():
                responses = operation.get("responses") if isinstance(operation, dict) else None
                if isinstance(responses, dict):
                    responses.pop("422", None)
    components = document.get("components")
    schemas = components.get("schemas") if isinstance(components, dict) else None
    if isinstance(schemas, dict):
        for name in _UNUSED_SCHEMAS:
            schemas.pop(name, None)


class _SimoneAPI(FastAPI):
    """FastAPI whose OpenAPI document lists only the responses the server sends."""

    def openapi(self) -> dict[str, object]:
        document: dict[str, object] = super().openapi()  # generated once, then cached
        _drop_validation_422(document)  # idempotent, so the cached copy is safe to edit
        return document


# Writes one board brief's script (``core.board_script_job.write_board_script``).
BoardScriptWriter = Callable[[str], None]
# Writes one video's post draft (``agents.publisher.post_draft_job.write_board_post_draft``).
BoardPostDraftWriter = Callable[[str], None]


@dataclass(frozen=True)
class _QueuedJob:
    """What shutdown does for a job it cancelled before it started."""

    brief_id: str
    when_cancelled: Callable[[], None]


class _Pool:
    """The worker pool, created in the lifespan and shut down when the app stops. Research runs,
    script jobs and post draft jobs share it.

    ``submitted`` maps each queued or running future to its job, so the jobs that shutdown
    cancels before they start get their own cancel action: a research run marks its brief
    ``interrupted``, a script job marks only its script failed, a post draft job only its draft.
    """

    def __init__(self) -> None:
        self.executor: ThreadPoolExecutor | None = None
        self.lock = threading.Lock()
        self.submitted: dict[Future[None], _QueuedJob] = {}

    def submit(
        self, executor: ThreadPoolExecutor, job: Callable[[], None], queued: _QueuedJob
    ) -> None:
        """Submit and record under one lock, so shutdown never misses a job it cancelled.

        Raises ``RuntimeError`` when the executor has been shut down."""
        with self.lock:
            future = executor.submit(job)
            self.submitted[future] = queued
        future.add_done_callback(self._forget)

    def _forget(self, future: Future[None]) -> None:
        if future.cancelled():
            return  # kept: shutdown runs its cancel action
        with self.lock:
            self.submitted.pop(future, None)

    def take_cancelled(self) -> list[_QueuedJob]:
        with self.lock:
            cancelled = [job for fut, job in self.submitted.items() if fut.cancelled()]
            self.submitted.clear()
        return cancelled


def _mark_interrupted(session_factory: SessionFactory, brief_id: str) -> None:
    """Finish a brief whose run never started; guarded, so a finished brief is left alone."""
    try:
        with session_factory() as session:
            finish_brief(
                session,
                brief_id,
                status="error",
                passed=None,
                brief=None,
                error_detail=INTERRUPTED,
                rulebook_version=None,
                pins=PINS,
            )
    except Exception:
        logger.exception("could not mark brief %s interrupted", brief_id)


def _fail_script(session_factory: SessionFactory, brief_id: str, reason: str) -> None:
    """Mark a brief's writing script failed, never the brief; guarded, so a finished script is
    left alone."""
    try:
        with session_factory() as session:
            fail_script(session, brief_id, reason=reason)
    except Exception:
        logger.exception("could not mark the script of brief %s failed", brief_id)


def _interrupt_post_draft(session_factory: SessionFactory, brief_id: str) -> None:
    """Fail a post's draft that is still ``writing`` as stopped, keeping its text; guarded,
    so a finished draft is left alone."""
    try:
        with session_factory() as session:
            interrupt_writing_draft_for_brief(session, brief_id)
    except Exception:
        logger.exception("could not mark the draft of brief %s interrupted", brief_id)


def _fail_post_draft(session_factory: SessionFactory, brief_id: str, reason: str) -> None:
    """Fail a post's draft that is still ``writing`` with a plain reason, keeping its text;
    guarded, so a finished draft is left alone."""
    try:
        with session_factory() as session:
            fail_draft(session, brief_id, reason=reason, cost_usd=0.0)
    except Exception:
        logger.exception("could not mark the draft of brief %s failed", brief_id)


def _interrupt_dead_runs(session_factory: SessionFactory) -> None:
    """At startup: every ``api`` brief still ``running`` died with an earlier server (a crash or
    hard kill), because runs live inside the server process. Experiment briefs are untouched.
    Best effort: a database that cannot be reached is logged, and the server still starts."""
    try:
        with session_factory() as session:
            interrupted = interrupt_running_api_briefs(session, pins=PINS)
    except Exception:
        logger.exception("could not mark interrupted runs at startup")
        return
    if interrupted:
        logger.warning("marked %d runs interrupted at startup", len(interrupted))


def _interrupt_dead_scripts(session_factory: SessionFactory) -> None:
    """At startup: every script still ``writing`` died with an earlier server, like research
    runs. Its card shows "Couldn't write the script" with Retry. Best effort, as above."""
    try:
        with session_factory() as session:
            interrupted = interrupt_writing_scripts(session)
    except Exception:
        logger.exception("could not mark interrupted scripts at startup")
        return
    if interrupted:
        logger.warning("marked %d scripts interrupted at startup", len(interrupted))


def _interrupt_dead_post_drafts(session_factory: SessionFactory) -> None:
    """At startup: every post draft still ``writing`` died with an earlier server. The panel
    shows it failed as stopped, with Write again; nothing restarts by itself. Best effort,
    as above."""
    try:
        with session_factory() as session:
            interrupted = interrupt_writing_drafts(session)
    except Exception:
        logger.exception("could not mark interrupted post drafts at startup")
        return
    if interrupted:
        logger.warning("marked %d post drafts interrupted at startup", len(interrupted))


def _record_dead_youtube_uploads(session_factory: SessionFactory) -> None:
    """At startup: an upload to YouTube still ``posting`` stopped with an earlier server. The
    video may have arrived, so the owner is told to check the channel; nothing is sent again by
    itself. Best effort, as above."""
    try:
        with session_factory() as session:
            stopped_count = record_stopped_postings(
                session,
                "youtube",
                reason=STOPPED_WHILE_POSTING_TO_YOUTUBE,
                may_already_be_posted=True,
            )
    except Exception:
        logger.exception("could not mark stopped YouTube uploads at startup")
        return
    if stopped_count:
        logger.warning("marked %d YouTube uploads stopped at startup", stopped_count)


def _record_dead_instagram_posts(session_factory: SessionFactory) -> None:
    """At startup: the same for Instagram. Only a try with a saved container id can have been
    published, and it keeps that id, so the next Post asks Instagram first. Best effort, as
    above."""
    try:
        with session_factory() as session:
            stopped_count = record_stopped_postings(
                session, "instagram", reason=STOPPED_WHILE_PUBLISHING, with_saved_container=True
            )
            stopped_count += record_stopped_postings(
                session, "instagram", reason=STOPPED_BEFORE_PUBLISHING, with_saved_container=False
            )
    except Exception:
        logger.exception("could not mark stopped Instagram posts at startup")
        return
    if stopped_count:
        logger.warning("marked %d Instagram posts stopped at startup", stopped_count)


def _interrupt_dead_videos(session_factory: SessionFactory) -> None:
    """At startup: a video still waiting or being made died with an earlier server. It is
    marked failed ("Interrupted") at the step it was on, so Retry picks up from there. Best
    effort, as above."""
    try:
        with session_factory() as session:
            interrupted = interrupt_unfinished_videos(session)
    except Exception:
        logger.exception("could not mark interrupted videos at startup")
        return
    if interrupted:
        logger.warning("marked %d videos interrupted at startup", len(interrupted))


def _interrupt_video(session_factory: SessionFactory, brief_id: str) -> None:
    """A video the lane dropped at shutdown, or couldn't queue: failed, "Interrupted"; guarded,
    so a finished video is left alone."""
    try:
        with session_factory() as session:
            fail_video(session, brief_id, reason=VIDEO_INTERRUPTED_REASON)
    except Exception:
        logger.exception("could not mark the video of brief %s interrupted", brief_id)


def _warn_if_video_tools_missing(video_tools_problem: Callable[[], str | None]) -> None:
    problem = video_tools_problem()
    if problem is not None:
        logger.warning("%s; Make video will say so until it's fixed", problem)


def _run_in_background(name: str, check: Callable[[], None]) -> None:
    """Run a startup check on its own thread, so it never delays startup or stops the server."""

    def run_and_log_failure() -> None:
        try:
            check()
        except Exception:
            logger.warning("startup check %s failed", name, exc_info=True)

    threading.Thread(target=run_and_log_failure, name=name, daemon=True).start()


class _VideoLaneSlot:
    """Holds the video lane while the server runs and can make videos; empty otherwise."""

    def __init__(self) -> None:
        self.lane: VideoLane | None = None


class _BackgroundJobs:
    """The research runs, script jobs, post draft jobs and posting jobs of one server, queued on
    its one worker pool."""

    def __init__(
        self,
        pool: _Pool,
        session_factory: SessionFactory,
        runner: PipelineRunner,
        script_writer: BoardScriptWriter,
        post_draft_writer: BoardPostDraftWriter,
    ) -> None:
        self._pool = pool
        self._session_factory = session_factory
        self._runner = runner
        self._script_writer = script_writer
        self._post_draft_writer = post_draft_writer

    @property
    def executor(self) -> ThreadPoolExecutor | None:
        """The worker pool's executor; ``None`` before the server starts and after it stops."""
        return self._pool.executor

    def _write_script_never_raising(self, brief_id: str) -> None:
        try:
            self._script_writer(brief_id)
        except Exception:
            logger.exception("script job for brief %s crashed", brief_id)
            _fail_script(self._session_factory, brief_id, WENT_WRONG_REASON)

    def submit_script_job(self, executor: ThreadPoolExecutor, brief_id: str) -> None:
        """Queue the script job of a brief whose script is ``writing``. Raises ``RuntimeError``
        when the pool has been shut down."""
        self._pool.submit(
            executor,
            lambda: self._write_script_never_raising(brief_id),
            _QueuedJob(
                brief_id,
                when_cancelled=lambda: _fail_script(
                    self._session_factory, brief_id, SCRIPT_INTERRUPTED_REASON
                ),
            ),
        )

    def _write_post_draft_never_raising(self, brief_id: str) -> None:
        try:
            self._post_draft_writer(brief_id)
        except Exception:
            logger.exception("post draft job for brief %s crashed", brief_id)
            _fail_post_draft(self._session_factory, brief_id, WENT_WRONG_REASON)

    def submit_post_draft_job(self, executor: ThreadPoolExecutor, brief_id: str) -> None:
        """Queue the draft job of a post whose draft is ``writing``. Raises ``RuntimeError``
        when the pool has been shut down."""
        self._pool.submit(
            executor,
            lambda: self._write_post_draft_never_raising(brief_id),
            _QueuedJob(
                brief_id,
                when_cancelled=lambda: _interrupt_post_draft(self._session_factory, brief_id),
            ),
        )

    def submit_posting_job(
        self,
        executor: ThreadPoolExecutor,
        posting_try: PostingTry,
        job: Callable[[SessionFactory], None],
        reason_when_never_started: str,
    ) -> None:
        """Queue one platform's posting job. If shutdown cancels it before it starts, only that
        platform's delivery fails. Raises ``RuntimeError`` when the pool has been shut down."""
        self._pool.submit(
            executor,
            lambda: job(self._session_factory),
            _QueuedJob(
                posting_try.brief_id,
                when_cancelled=lambda: save_posting_failure(
                    self._session_factory, posting_try, reason=reason_when_never_started
                ),
            ),
        )

    def submit_research_run(self, executor: ThreadPoolExecutor, brief_id: str, topic: str) -> None:
        """Queue the research run of a brief saved as ``running``. Raises ``RuntimeError`` when
        the pool has been shut down."""
        self._pool.submit(
            executor,
            lambda: self.research_then_queue_script(brief_id, topic),
            _QueuedJob(
                brief_id,
                when_cancelled=lambda: _mark_interrupted(self._session_factory, brief_id),
            ),
        )

    def _queue_script_if_waiting(self, brief_id: str) -> None:
        """After a research run: a passed board brief was saved with a ``writing`` script row
        (same transaction), so submit its job. If the server is shutting down, or the check for
        that row fails, the script is marked failed ("Interrupted") so Retry shows, and the brief
        is left alone."""
        try:
            with self._session_factory() as session:
                waiting = has_writing_script(session, brief_id)
        except Exception:
            logger.exception("could not check for a script waiting on brief %s", brief_id)
            # Guarded: only a row still ``writing`` is failed; a brief with no script is untouched.
            _fail_script(self._session_factory, brief_id, SCRIPT_INTERRUPTED_REASON)
            return
        if not waiting:
            return
        executor = self.executor
        if executor is None:
            _fail_script(self._session_factory, brief_id, SCRIPT_INTERRUPTED_REASON)
            return
        try:
            self.submit_script_job(executor, brief_id)
        except RuntimeError:  # the pool was shut down meanwhile
            _fail_script(self._session_factory, brief_id, SCRIPT_INTERRUPTED_REASON)

    def research_then_queue_script(self, brief_id: str, topic: str) -> None:
        """Run one pipeline; whatever happens, never let it escape the worker thread. Then queue
        the brief's script if it passed, even when the run crashed after saving."""
        try:
            self._runner(brief_id, topic)
        except Exception:
            logger.exception("pipeline run %s crashed", brief_id)
        self._queue_script_if_waiting(brief_id)


class _PostJobQueue:
    """Where the post routes queue draft jobs and posting jobs: the worker pool, through the
    background jobs."""

    def __init__(
        self, jobs: _BackgroundJobs, account_dependencies: ConnectedAccountsDependencies
    ) -> None:
        self._jobs = jobs
        self._google_http_client = account_dependencies.google_http_client
        self._instagram_http_client = account_dependencies.instagram_http_client
        self._sleep = account_dependencies.sleep

    def is_accepting(self) -> bool:
        return self._jobs.executor is not None

    def queue_draft(self, brief_id: str) -> bool:
        return self._submit(lambda executor: self._jobs.submit_post_draft_job(executor, brief_id))

    def queue_youtube(self, posting_order: YouTubePostingOrder) -> bool:
        def job(session_factory: SessionFactory) -> None:
            post_to_youtube(
                posting_order, session_factory=session_factory, http_client=self._google_http_client
            )

        posting_try = posting_order.post.posting_try_on("youtube")
        reason = reason_with_earlier_warning(
            posting_order.post.delivery_on("youtube"), STOPPED_BEFORE_SENDING_TO_YOUTUBE
        )
        return self._submit(
            lambda executor: self._jobs.submit_posting_job(executor, posting_try, job, reason)
        )

    def queue_instagram(self, posting_order: InstagramPostingOrder) -> bool:
        def job(session_factory: SessionFactory) -> None:
            post_to_instagram(
                posting_order,
                session_factory=session_factory,
                http_client=self._instagram_http_client,
                open_video_link=choose_link_opener(posting_order.addresses),
                sleep=self._sleep,
            )

        posting_try = posting_order.post.posting_try_on("instagram")
        # An earlier try that ended unclearly is still unclear when this one never started.
        reason = reason_when_stopped(posting_order.post.delivery_on("instagram"))
        return self._submit(
            lambda executor: self._jobs.submit_posting_job(executor, posting_try, job, reason)
        )

    def _submit(self, submit_on: Callable[[ThreadPoolExecutor], None]) -> bool:
        """False when the pool has been stopped, in which case nothing was queued."""
        executor = self._jobs.executor
        if executor is None:
            return False
        try:
            submit_on(executor)
        except RuntimeError:  # the pool was shut down meanwhile
            return False
        return True


def _make_lifespan(
    *,
    settings: Settings,
    session_factory: SessionFactory,
    pool: _Pool,
    video_lane_slot: _VideoLaneSlot,
    video_job: VideoJob | None,
    video_tools_problem: Callable[[], str | None],
    on_startup: Callable[[], None] | None,
    on_shutdown: Callable[[], None] | None,
) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    """The app's lifespan: start the worker pool and video lane, and stop them at shutdown."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        del app
        _interrupt_dead_runs(session_factory)  # before any run of this server can start
        _interrupt_dead_scripts(session_factory)
        _interrupt_dead_post_drafts(session_factory)
        _record_dead_youtube_uploads(session_factory)
        _record_dead_instagram_posts(session_factory)
        _interrupt_dead_videos(session_factory)
        pool.executor = ThreadPoolExecutor(
            max_workers=settings.max_concurrent_runs, thread_name_prefix="simone-run"
        )
        if video_job is not None:
            _start_video_lane(session_factory, video_lane_slot, video_job, video_tools_problem)
        if on_startup is not None:
            _run_in_background("simone-startup-check", on_startup)
        try:
            yield
        finally:
            _stop_video_lane_then_pool(pool, video_lane_slot, on_shutdown)

    return lifespan


def _start_video_lane(
    session_factory: SessionFactory,
    video_lane_slot: _VideoLaneSlot,
    video_job: VideoJob,
    video_tools_problem: Callable[[], str | None],
) -> None:
    """Start the lane that makes videos one at a time."""
    video_lane = VideoLane(video_job, lambda brief_id: _interrupt_video(session_factory, brief_id))
    video_lane_slot.lane = video_lane
    video_lane.start()
    # Warm the video tools check, so the first Make video doesn't wait for it (npx can
    # be slow on first use); it is remembered once it passes.
    _run_in_background(
        "simone-video-tools-check",
        lambda: _warn_if_video_tools_missing(video_tools_problem),
    )


def _stop_video_lane_then_pool(
    pool: _Pool, video_lane_slot: _VideoLaneSlot, on_shutdown: Callable[[], None] | None
) -> None:
    """Stop the video lane, then the worker pool, then run the shutdown hook."""
    video_lane, video_lane_slot.lane = video_lane_slot.lane, None
    if video_lane is not None:  # first, so a video stops while research finishes
        video_lane.stop(wait_seconds=VIDEO_SHUTDOWN_WAIT_SECONDS)
    executor, pool.executor = pool.executor, None
    if executor is None:  # narrows the type for mypy; the lifespan always sets the executor
        raise RuntimeError("the worker pool was already stopped")
    executor.shutdown(wait=True, cancel_futures=True)  # jobs already executing finish
    for cancelled in pool.take_cancelled():
        cancelled.when_cancelled()
    if on_shutdown is not None:
        on_shutdown()  # after the jobs finish, so their Langfuse data is sent


def _running_worker_pool(jobs: _BackgroundJobs) -> ThreadPoolExecutor:
    """The worker pool's executor, or a 503 when the server isn't running."""
    executor = jobs.executor
    if executor is None:
        raise HTTPException(status_code=503, detail="server is not running")
    return executor


def _queue_research_on_worker_pool(
    jobs: _BackgroundJobs,
    session_factory: SessionFactory,
    executor: ThreadPoolExecutor,
    brief_id: str,
    topic: str,
) -> CreateBriefResponse:
    """Queue the research of a brief already saved as running. If the server is shutting down,
    the brief is marked interrupted and the request gets a 503."""
    try:
        jobs.submit_research_run(executor, brief_id, topic)
    except RuntimeError:  # the executor was shut down after the row was inserted
        _mark_interrupted(session_factory, brief_id)
        raise HTTPException(status_code=503, detail="server is shutting down") from None
    return CreateBriefResponse(id=brief_id, status="running")


def _start_research_run(
    jobs: _BackgroundJobs, session_factory: SessionFactory, body: CreateBriefRequest
) -> CreateBriefResponse:
    """Save a running brief and queue its research on the worker pool."""
    executor = _running_worker_pool(jobs)
    with session_factory() as session:
        brief_id = create_running_brief(session, topic=body.topic, origin="api", forced=body.force)
    return _queue_research_on_worker_pool(jobs, session_factory, executor, brief_id, body.topic)


def _retry_research_run(
    jobs: _BackgroundJobs, session_factory: SessionFactory, failed_brief_id: str
) -> CreateBriefResponse:
    """Start a new research run on a failed brief's topic in its place on the board, or refuse
    with the reason."""
    executor = _running_worker_pool(jobs)
    with session_factory() as session:
        retry = retry_failed_research(session, failed_brief_id)
    # Every outcome but "started" is a refusal (the None checks also narrow the types).
    if retry.outcome != "started" or retry.new_brief_id is None or retry.topic is None:
        status_code, message = RETRY_RESEARCH_REFUSALS[retry.outcome]
        raise HTTPException(status_code=status_code, detail=message)
    return _queue_research_on_worker_pool(
        jobs, session_factory, executor, retry.new_brief_id, retry.topic
    )


def _read_brief_for_board(
    session_factory: SessionFactory, brief_id: str, *, show_in_folder_works: bool
) -> BriefOut:
    """One brief with its sources, script and video, or a 404."""
    with session_factory() as session:
        record = get_brief(session, brief_id)
        source_urls = get_source_urls(session, brief_id) if record is not None else {}
        script = get_script_for_brief(session, brief_id) if record is not None else None
        video = get_video_for_brief(session, brief_id) if record is not None else None
    if record is None:
        raise HTTPException(status_code=404, detail="not found")
    return BriefOut.from_record(
        record, source_urls, script, video, can_show_in_folder=show_in_folder_works
    )


def _add_brief_routes(
    app: FastAPI,
    jobs: _BackgroundJobs,
    session_factory: SessionFactory,
    *,
    settings: Settings,
    show_in_folder_works: bool,
) -> None:
    """The routes that start research and read briefs: POST /briefs, POST
    /briefs/{brief_id}/retry, GET /briefs/{brief_id} and GET /briefs."""
    foreign_websites_refused = board_only_guard(settings)

    @app.post(
        "/briefs",
        dependencies=foreign_websites_refused,
        status_code=202,
        response_model=CreateBriefResponse,
        responses={400: {"model": ErrorOut}, 503: {"model": ErrorOut}},
    )
    def post_brief(body: CreateBriefRequest) -> CreateBriefResponse:
        return _start_research_run(jobs, session_factory, body)

    @app.post(
        "/briefs/{brief_id}/retry",
        dependencies=foreign_websites_refused,
        status_code=202,
        response_model=CreateBriefResponse,
        responses={404: {"model": ErrorOut}, 409: {"model": ErrorOut}, 503: {"model": ErrorOut}},
    )
    def post_retry_research(brief_id: str) -> CreateBriefResponse:
        """Research a failed board brief's topic again (the board's Retry on a research card).
        The new brief takes the failed one's place on the board; the failed one is kept."""
        return _retry_research_run(jobs, session_factory, brief_id)

    @app.get(
        "/briefs/{brief_id}",
        response_model=BriefOut,
        responses={404: {"model": ErrorOut}},
    )
    def get_one(brief_id: str) -> BriefOut:
        return _read_brief_for_board(
            session_factory, brief_id, show_in_folder_works=show_in_folder_works
        )

    @app.get("/briefs", response_model=BriefListOut, responses={400: {"model": ErrorOut}})
    def list_all(
        status: Status | None = None,
        passed: bool | None = None,
        origin: Origin = "api",
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: str | None = None,
        active: bool = False,  # only briefs with research running or a script being written
    ) -> BriefListOut:
        with session_factory() as session:
            page = list_briefs(
                session,
                status=status,
                passed=passed,
                origin=origin,
                limit=limit,
                cursor=cursor,
                active=active,
            )
        return BriefListOut(
            items=[BriefSummaryOut.from_summary(item) for item in page.items],
            next_cursor=page.next_cursor,
        )


def _card_of_brief(session_factory: SessionFactory, brief_id: str) -> CardOut:
    """A brief's card as the board shows it, or a 404."""
    with session_factory() as session:
        record = get_brief(session, brief_id)
    if record is None:
        raise HTTPException(status_code=404, detail="not found")
    return card_for(record)


def _move_card_to_issues(session_factory: SessionFactory, brief_id: str) -> CardOut:
    """Put a brief's card in the Issues column and return the card, or a 404."""
    with session_factory() as session:
        found = move_brief_to_issues(session, brief_id)
    if not found:
        raise HTTPException(status_code=404, detail="not found")
    return _card_of_brief(session_factory, brief_id)


def _save_owner_note_on_card(
    session_factory: SessionFactory, brief_id: str, note: OwnerNoteRequest
) -> CardOut:
    """Save the owner's note on a brief's card and return the card, or a 404."""
    with session_factory() as session:
        found = save_owner_note(session, brief_id, text=note.text, addressed=note.addressed)
    if not found:
        raise HTTPException(status_code=404, detail="not found")
    return _card_of_brief(session_factory, brief_id)


def _add_issues_and_note_routes(
    app: FastAPI, *, settings: Settings, session_factory: SessionFactory
) -> None:
    """The routes behind a card's Move to Issues button and its note box: POST
    /briefs/{brief_id}/move-to-issues and PUT /briefs/{brief_id}/note. Both answer with the
    card as it is now, so the board can show it at once."""
    foreign_websites_refused = board_only_guard(settings)

    @app.post(
        "/briefs/{brief_id}/move-to-issues",
        dependencies=foreign_websites_refused,
        response_model=CardOut,
        responses={403: {"model": ErrorOut}, 404: {"model": ErrorOut}},
    )
    def post_move_to_issues(brief_id: str) -> CardOut:
        """Move a card to the Issues column, where it stays (there is no way back yet). It
        keeps its state and buttons. Pressing it again changes nothing."""
        return _move_card_to_issues(session_factory, brief_id)

    @app.put(
        "/briefs/{brief_id}/note",
        dependencies=foreign_websites_refused,
        response_model=CardOut,
        responses={400: {"model": ErrorOut}, 403: {"model": ErrorOut}, 404: {"model": ErrorOut}},
    )
    def put_owner_note(brief_id: str, note: OwnerNoteRequest) -> CardOut:
        """Save the owner's one note on a card and whether it was addressed. Empty text
        clears the note."""
        return _save_owner_note_on_card(session_factory, brief_id, note)


def _start_script_job(
    jobs: _BackgroundJobs, session_factory: SessionFactory, brief_id: str
) -> WriteScriptResponse:
    """Mark the brief's script as writing and queue its job, or refuse with the reason."""
    executor = jobs.executor
    if executor is None:
        raise HTTPException(status_code=503, detail="server is not running")
    try:
        with session_factory() as session:
            outcome = start_script_on_request(session, brief_id)
    except IntegrityError:  # another request inserted the brief's script first
        outcome = "already_writing"
    if outcome != "started":
        status_code, message = SCRIPT_REFUSALS[outcome]
        raise HTTPException(status_code=status_code, detail=message)
    try:
        jobs.submit_script_job(executor, brief_id)
    except RuntimeError:  # the executor was shut down after the row was written
        _fail_script(session_factory, brief_id, SCRIPT_INTERRUPTED_REASON)
        raise HTTPException(status_code=503, detail="server is shutting down") from None
    return WriteScriptResponse(id=brief_id, script_status="writing")


def _add_script_routes(
    app: FastAPI, jobs: _BackgroundJobs, session_factory: SessionFactory, *, settings: Settings
) -> None:
    """The route that writes a brief's script: POST /briefs/{brief_id}/script."""
    foreign_websites_refused = board_only_guard(settings)

    @app.post(
        "/briefs/{brief_id}/script",
        dependencies=foreign_websites_refused,
        status_code=202,
        response_model=WriteScriptResponse,
        responses={404: {"model": ErrorOut}, 409: {"model": ErrorOut}, 503: {"model": ErrorOut}},
    )
    def post_script(brief_id: str) -> WriteScriptResponse:
        """Write the script of a passed board brief that has none, or whose script failed (the
        board's "Write script" and Retry buttons)."""
        return _start_script_job(jobs, session_factory, brief_id)


def _start_video_job(
    lane: VideoLane | None,
    session_factory: SessionFactory,
    settings: Settings,
    video_tools_problem: Callable[[], str | None],
    brief_id: str,
) -> MakeVideoResponse:
    """Mark the brief's video as waiting and queue it in the video lane, or refuse with the
    reason."""
    if lane is None or lane.is_stopping():
        raise HTTPException(status_code=503, detail="This server can't make videos right now")
    problem = video_tools_problem()
    if problem is not None:
        raise HTTPException(status_code=503, detail=problem)
    try:
        with session_factory() as session:
            outcome = start_video_on_request(
                session,
                brief_id,
                working_dir=str(settings.video_work_dir / CARD_FOLDER_NAME / brief_id),
                cost_limit_usd=settings.video_cost_limit_usd,
            )
    except IntegrityError:  # another request added the brief's video first
        outcome = "already_queued"
    if outcome not in ("queued", "requeued"):
        status_code, message = VIDEO_REFUSALS[outcome]
        raise HTTPException(status_code=status_code, detail=message)
    try:
        lane.submit(brief_id)
    except RuntimeError:  # the lane was stopped after the row was written
        _interrupt_video(session_factory, brief_id)
        raise HTTPException(status_code=503, detail="server is shutting down") from None
    return MakeVideoResponse(id=brief_id, video_status="waiting")


def _stop_video_job(session_factory: SessionFactory, brief_id: str) -> StopVideoResponse:
    """Ask for the brief's video to stop, or refuse with the reason."""
    with session_factory() as session:
        outcome = request_video_stop(session, brief_id)
    if outcome == "stopped":
        return StopVideoResponse(id=brief_id, video_status="failed")
    if outcome == "stopping":
        return StopVideoResponse(id=brief_id, video_status="making")
    status_code, message = VIDEO_STOP_REFUSALS[outcome]
    raise HTTPException(status_code=status_code, detail=message)


def _made_video_file(
    session_factory: SessionFactory, video_store: FinishedVideoStore, brief_id: str
) -> Path:
    """The made video's file, from the path recorded on its row only (ADR 0038), once the store
    has opened it: a file this computer won't let the server read is a plain 409, not a crash
    halfway through sending it."""
    with session_factory() as session:
        video = get_video_for_brief(session, brief_id)
    if video is None or video.status != "ready" or video.video_path is None:
        raise HTTPException(status_code=404, detail=MOVED_OR_DELETED)
    try:
        return video_store.readable_video_file(video.video_path)
    except VideoFileUnavailableError as unavailable:
        if unavailable.state == "cannot_open":
            logger.warning("The video file can't be opened: %s", video.video_path)
            raise HTTPException(status_code=409, detail=CANNOT_OPEN_VIDEO_FILE) from None
        raise HTTPException(status_code=404, detail=MOVED_OR_DELETED) from None


def _show_video_in_folder(
    session_factory: SessionFactory,
    video_store: FinishedVideoStore,
    reveal_in_folder: Callable[[Path], None],
    brief_id: str,
    *,
    show_in_folder_works: bool,
) -> Response:
    """Open Finder with the made video selected."""
    if not show_in_folder_works:
        raise HTTPException(status_code=409, detail=NOT_ON_A_MAC)
    path = _made_video_file(session_factory, video_store, brief_id)
    try:
        reveal_in_folder(path)
    except RevealFailedError:
        logger.exception("Finder couldn't show %s", path)
        raise HTTPException(status_code=500, detail=FINDER_FAILED) from None
    return Response(status_code=204)


def _add_video_routes(
    app: FastAPI,
    *,
    settings: Settings,
    session_factory: SessionFactory,
    video_lane_slot: _VideoLaneSlot,
    video_tools_problem: Callable[[], str | None],
    reveal_in_folder: Callable[[Path], None],
    show_in_folder_works: bool,
) -> None:
    """The routes that make, stop and show a brief's video: POST /briefs/{brief_id}/video,
    .../video/stop, .../video/file, .../video/cover and .../video/show-in-folder."""
    foreign_websites_refused = board_only_guard(settings)
    video_store = LocalFolderVideoStore(settings.videos_dir)

    @app.post(
        "/briefs/{brief_id}/video",
        dependencies=foreign_websites_refused,
        status_code=202,
        response_model=MakeVideoResponse,
        responses={404: {"model": ErrorOut}, 409: {"model": ErrorOut}, 503: {"model": ErrorOut}},
    )
    def post_video(brief_id: str) -> MakeVideoResponse:
        """Make a board brief's video, or continue a failed one (the board's Make video and
        Retry buttons, and ``make_video``). It waits its turn in the video lane."""
        return _start_video_job(
            video_lane_slot.lane, session_factory, settings, video_tools_problem, brief_id
        )

    @app.post(
        "/briefs/{brief_id}/video/stop",
        dependencies=foreign_websites_refused,
        status_code=202,
        response_model=StopVideoResponse,
        responses={404: {"model": ErrorOut}, 409: {"model": ErrorOut}},
    )
    def post_stop_video(brief_id: str) -> StopVideoResponse:
        """The board's Stop button: a waiting video stops at once, a video being made at its
        job's next check (between paid calls)."""
        return _stop_video_job(session_factory, brief_id)

    @app.get(
        "/briefs/{brief_id}/video/file",
        response_class=FileResponse,
        responses={
            200: {"content": {"video/mp4": {}}},
            206: {"content": {"video/mp4": {}}},
            404: {"model": ErrorOut},
            409: {"model": ErrorOut},
        },
    )
    def get_video_file(brief_id: str, download: bool = False) -> FileResponse:
        """The made video, for the panel's player (Range requests let it seek), or with
        ``download=true`` as a file the browser saves, named after the topic."""
        path = _made_video_file(session_factory, video_store, brief_id)
        if download:
            return FileResponse(path, media_type="video/mp4", filename=path.name)
        return FileResponse(path, media_type="video/mp4")

    @app.get(
        "/briefs/{brief_id}/video/cover",
        response_class=Response,
        responses={
            200: {"content": {"image/jpeg": {}}},
            404: {"model": ErrorOut},
            409: {"model": ErrorOut},
        },
    )
    def get_video_cover(brief_id: str) -> Response:
        """The made video's first picture, for its card on the board."""
        cover = load_or_make_cover_picture(_made_video_file(session_factory, video_store, brief_id))
        if cover is None:
            raise HTTPException(status_code=404, detail=NO_COVER_PICTURE)
        return Response(cover, media_type="image/jpeg", headers=COVER_MAY_BE_KEPT_FOR_AN_HOUR)

    @app.post(
        "/briefs/{brief_id}/video/show-in-folder",
        dependencies=foreign_websites_refused,
        status_code=204,
        responses={404: {"model": ErrorOut}, 409: {"model": ErrorOut}, 500: {"model": ErrorOut}},
    )
    def post_show_in_folder(brief_id: str) -> Response:
        """Open Finder with the made video selected (the panel's Show in folder button)."""
        return _show_video_in_folder(
            session_factory,
            video_store,
            reveal_in_folder,
            brief_id,
            show_in_folder_works=show_in_folder_works,
        )


def _write_no_post_draft(brief_id: str) -> None:
    """The draft writer of a server built without one: writes nothing."""
    del brief_id


def create_app(
    *,
    settings: Settings,
    session_factory: SessionFactory,
    runner: PipelineRunner,
    script_writer: BoardScriptWriter,
    post_draft_writer: BoardPostDraftWriter | None = None,
    on_startup: Callable[[], None] | None = None,
    on_shutdown: Callable[[], None] | None = None,
    video_job: VideoJob | None = None,
    video_tools_problem: Callable[[], str | None] = lambda: None,
    reveal_in_folder: Callable[[Path], None] = reveal_in_finder,
    can_show_in_folder: bool | None = None,
    connected_accounts: ConnectedAccountsDependencies | None = None,
) -> FastAPI:
    """The API. ``runner`` runs research for one brief; ``script_writer`` writes one board
    brief's script and ``post_draft_writer`` one video's post draft (``None``: this server writes
    none, as in tests that never press Publish). All run on the one worker pool. ``video_job``
    makes one brief's video, one at a time in the video lane (``None``: this server can't make
    videos); ``video_tools_problem`` says why the video tools aren't ready, or ``None``.
    ``reveal_in_folder`` opens Finder at a made video (Show in folder), which only works when
    ``can_show_in_folder`` (default: the server is on a Mac). ``connected_accounts`` replaces the
    Google and Instagram clients, clock, waits and login attempts used to connect and to post.
    ``on_startup`` runs once in the background after the startup sweeps (the scriptwriter and
    publisher prompt warnings); ``on_shutdown`` runs after the pool has
    finished (sending Langfuse data)."""
    pool = _Pool()
    jobs = _BackgroundJobs(
        pool, session_factory, runner, script_writer, post_draft_writer or _write_no_post_draft
    )
    account_dependencies = connected_accounts or ConnectedAccountsDependencies()
    instagram = InstagramConnection(settings, account_dependencies.instagram_http_client)
    show_in_folder_works = (
        can_reveal_in_finder() if can_show_in_folder is None else can_show_in_folder
    )
    video_lane_slot = _VideoLaneSlot()

    lifespan = _make_lifespan(
        settings=settings,
        session_factory=session_factory,
        pool=pool,
        video_lane_slot=video_lane_slot,
        video_job=video_job,
        video_tools_problem=video_tools_problem,
        on_startup=on_startup,
        on_shutdown=on_shutdown,
    )
    app = _SimoneAPI(title="Simone", lifespan=lifespan)
    # The board runs on another address; browsers need the API to allow it. Only the configured
    # origins, and only what the board uses (a JSON POST is preflighted for Content-Type).
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_methods=["GET", "POST", "PUT"],  # PUT: saving a card's note
        allow_headers=["Content-Type"],
    )
    # A website can point its own name at 127.0.0.1, and the browser then treats Simone as part of
    # that website. Answering only to this computer's own names stops it.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(NAMES_OF_THIS_COMPUTER))
    app.add_exception_handler(RequestValidationError, _on_validation_error)
    app.add_exception_handler(StarletteHTTPException, _on_http_error)
    app.add_exception_handler(Exception, _on_unexpected_error)

    _add_brief_routes(
        app, jobs, session_factory, settings=settings, show_in_folder_works=show_in_folder_works
    )
    _add_issues_and_note_routes(app, settings=settings, session_factory=session_factory)
    _add_script_routes(app, jobs, session_factory, settings=settings)
    _add_video_routes(
        app,
        settings=settings,
        session_factory=session_factory,
        video_lane_slot=video_lane_slot,
        video_tools_problem=video_tools_problem,
        reveal_in_folder=reveal_in_folder,
        show_in_folder_works=show_in_folder_works,
    )
    add_connected_accounts_routes(
        app,
        settings=settings,
        session_factory=session_factory,
        dependencies=account_dependencies,
        instagram=instagram,
    )
    add_post_routes(
        app,
        settings=settings,
        session_factory=session_factory,
        account_dependencies=account_dependencies,
        instagram=instagram,
        job_queue=_PostJobQueue(jobs, account_dependencies),
    )
    return app


@dataclass(frozen=True)
class BuiltRunner:
    run: PipelineRunner
    flush: Callable[[], None]
    langfuse: Langfuse  # the pipeline's own client, so an experiment's spans nest with it


def build_gate_factory(settings: Settings, llm: LLMClient) -> GateFactory:
    """The judges gate's judges: the pipeline's one LLM client (its pins include ``judge_true``),
    Exa with the judge's own settings, and Jev, as the grounded judge uses it. No network calls."""
    search = ExaSearch(settings.exa_api_key, JUDGE_PINS)  # 5 results of up to 4,000 characters
    jev = JevClient(settings.openrouter_api_key)
    pin = PINS.steps["judge_true"]

    def judges(prompt: FetchedPrompt) -> GateJudges:
        return GateJudges(search=search, llm=llm, prompt=prompt, jev=jev, m3_pin=pin)

    return judges


def build_pipeline_runner(settings: Settings, factory: SessionFactory) -> BuiltRunner:
    """The real pipeline: LLMClient, a LangfuseTracer on its client, ExaSearch, the gate's judges.

    No network calls."""
    llm = LLMClient(settings, PINS, tracing_enabled=True)
    search = ExaSearch(settings.exa_api_key, PINS)
    deps = PipelineDeps(
        llm=llm,
        search=search,
        sessions=factory,
        clock=lambda: datetime.now(UTC),
        pins=PINS,
        # Langfuse: fetched every run. Local files: read once, at startup.
        prompts=choose_prompt_source(settings, llm.langfuse),
        gate=build_gate_factory(settings, llm),
        tracer=LangfuseTracer(llm.langfuse),  # the client LLMClient configured, not a second one
    )
    return BuiltRunner(run=make_runner(deps), flush=llm.flush, langfuse=llm.langfuse)


def _build_startup_prompt_check(
    settings: Settings, langfuse: PromptFetcher, agent_name: str
) -> Callable[[], None]:
    """Build the function the server calls at startup to compare one agent's prompt files with
    Langfuse production. With local prompts on, that function does nothing: the files are what
    runs."""

    def warn_if_differs() -> None:
        if not settings.use_local_prompts:
            warn_if_agent_prompt_differs(langfuse, agent_name)

    return warn_if_differs


@dataclass(frozen=True)
class BuiltScriptWriter:
    write: BoardScriptWriter
    flush: Callable[[], None]
    warn_if_prompt_differs: Callable[[], None]  # the startup warning (ADR 0039, amended)
    model: str


def build_board_script_writer(settings: Settings, factory: SessionFactory) -> BuiltScriptWriter:
    """The board's script job, with a second LLM client on the scriptwriter's pins, its prompt
    source, and its Langfuse client for the ``simone-write-script`` traces (so the model call
    nests under its trace). No network calls."""
    llm = LLMClient(settings, SCRIPTWRITER_PINS, tracing_enabled=True)
    deps = BoardScriptJobDeps(
        sessions=factory,
        llm_client=llm,
        prompts=choose_prompt_source(settings, llm.langfuse),
        tracer=LangfuseScriptTracer(llm.langfuse),
        model=SCRIPTWRITER_PINS.steps["write_script"].model,
    )
    return BuiltScriptWriter(
        write=lambda brief_id: write_board_script(brief_id, deps),
        flush=llm.flush,
        warn_if_prompt_differs=_build_startup_prompt_check(
            settings, llm.langfuse, SCRIPTWRITER_AGENT_NAME
        ),
        model=deps.model,
    )


@dataclass(frozen=True)
class BuiltPostDraftWriter:
    write: BoardPostDraftWriter
    flush: Callable[[], None]
    warn_if_prompt_differs: Callable[[], None]
    model: str


def build_board_post_draft_writer(
    settings: Settings, factory: SessionFactory
) -> BuiltPostDraftWriter:
    """The board's post draft job, with a third LLM client on the publisher's pins, its prompt
    source, and its own Langfuse client for the ``simone-write-post`` traces. No network
    calls."""
    llm = LLMClient(settings, PUBLISHER_PINS, tracing_enabled=True)
    deps = PostDraftJobDeps(
        sessions=factory,
        llm_client=llm,
        prompts=choose_prompt_source(settings, llm.langfuse),
        tracer=LangfusePostDraftTracer(llm.langfuse),
        model=PUBLISHER_PINS.steps["write_post"].model,
    )
    return BuiltPostDraftWriter(
        write=lambda brief_id: write_board_post_draft(brief_id, deps),
        flush=llm.flush,
        warn_if_prompt_differs=_build_startup_prompt_check(
            settings, llm.langfuse, PUBLISHER_AGENT_NAME
        ),
        model=deps.model,
    )


@dataclass(frozen=True)
class BuiltVideoMaker:
    make: VideoJob
    tools_problem: Callable[[], str | None]
    flush: Callable[[], None]


def build_video_maker(settings: Settings, factory: SessionFactory) -> BuiltVideoMaker:
    """The board's video job with the real card-video services (the editorial-stack look), and
    the video tools check (run when a video is asked for, and remembered once it passes). No
    network calls."""
    services = connect_card_services(settings)
    tools_ready = threading.Event()

    def make(brief_id: str, server_is_stopping: Callable[[], bool]) -> None:
        make_board_video(
            brief_id,
            BoardVideoJobDeps(
                sessions=factory,
                job_deps=services.job_deps,
                server_is_stopping=server_is_stopping,
            ),
        )

    def tools_problem() -> str | None:
        if tools_ready.is_set():
            return None
        missing = [check for check in check_tools_for(settings) if check.required and not check.ok]
        if missing:
            fixes = "; ".join(f"{check.tool}: {check.install_hint}" for check in missing)
            return f"The video tools aren't ready ({fixes})"
        tools_ready.set()
        return None

    return BuiltVideoMaker(
        make=make, tools_problem=tools_problem, flush=services.send_pending_traces_to_langfuse
    )


def _build(settings: Settings) -> FastAPI:
    factory = session_factory(make_engine(settings.database_url))
    research = build_pipeline_runner(settings, factory)
    scripts = build_board_script_writer(settings, factory)
    posts = build_board_post_draft_writer(settings, factory)
    videos = build_video_maker(settings, factory)

    def flush_all() -> None:
        research.flush()
        scripts.flush()
        posts.flush()
        videos.flush()

    def warn_if_any_prompt_differs() -> None:
        scripts.warn_if_prompt_differs()
        posts.warn_if_prompt_differs()

    return create_app(
        settings=settings,
        session_factory=factory,
        runner=research.run,
        script_writer=scripts.write,
        post_draft_writer=posts.write,
        on_startup=warn_if_any_prompt_differs,
        on_shutdown=flush_all,
        video_job=videos.make,
        video_tools_problem=videos.tools_problem,
    )


def build_app_from_environ(environ: Mapping[str, str]) -> FastAPI:
    """Build the production app from environment variables.

    Raises ConfigError naming the first missing or invalid variable.
    """
    return _build(load_settings(environ))


def build_app() -> FastAPI:
    """Build the production app from the process environment and ``.env``."""
    return _build(load_settings_from_env())


def main() -> None:
    """Load settings (environment, then ``.env``) and serve on ``SIMONE_HOST``: this computer
    only, unless set otherwise. Simone has no login."""
    logging.basicConfig(level=logging.INFO)
    try:
        settings = load_settings_from_env()
        app = build_app()
    except ConfigError as error:
        raise SystemExit(f"configuration error: {error}") from None
    install_secret_free_logs(settings.pretend_youtube_url, settings.pretend_instagram_url)
    uvicorn.run(app, host=settings.host, port=settings.port)


if __name__ == "__main__":
    main()
