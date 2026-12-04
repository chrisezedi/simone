"""The HTTP API. ``create_app`` takes its dependencies so tests control what runs in the background.

Start it (localhost only)::

    uv run --env-file .env simone
"""

import logging
import threading
from collections.abc import AsyncIterator, Callable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from langfuse import Langfuse
from sqlalchemy.exc import IntegrityError
from starlette.exceptions import HTTPException as StarletteHTTPException

from simone.api.models import (
    SCRIPT_REFUSALS,
    TOPIC_ERROR,
    BriefListOut,
    BriefOut,
    BriefSummaryOut,
    CreateBriefRequest,
    CreateBriefResponse,
    ErrorOut,
    WriteScriptResponse,
)
from simone.board_script_job import WENT_WRONG_REASON, BoardScriptJobDeps, write_board_script
from simone.config import (
    JUDGE_PINS,
    PINS,
    SCRIPTWRITER_PINS,
    ConfigError,
    Settings,
    load_settings,
    load_settings_from_env,
)
from simone.db.briefs_repo import (
    INTERRUPTED,
    Origin,
    Status,
    create_running_brief,
    finish_brief,
    get_brief,
    get_source_urls,
    interrupt_running_api_briefs,
    list_briefs,
)
from simone.db.connection import SessionFactory, make_engine, session_factory
from simone.db.scripts_repo import (
    SCRIPT_INTERRUPTED_REASON,
    fail_script,
    get_script_for_brief,
    has_writing_script,
    interrupt_writing_scripts,
    start_script_on_request,
)
from simone.db.videos_repo import interrupt_making_videos
from simone.llm.client import LLMClient
from simone.pipeline.gate import GateFactory, GateJudges
from simone.pipeline.jev import JevClient
from simone.pipeline.prompt_store import FetchedPrompt, LangfusePromptSource
from simone.pipeline.run import PipelineDeps, PipelineRunner, make_runner
from simone.scriptwriter_prompt_warning import warn_if_scriptwriter_prompt_differs
from simone.search.exa_search import ExaSearch
from simone.tracing import LangfuseScriptTracer, LangfuseTracer

logger = logging.getLogger(__name__)

HOST = "127.0.0.1"  # localhost only; there is no auth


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


async def _on_validation_error(request: Request, exc: Exception) -> JSONResponse:
    del request
    if isinstance(exc, RequestValidationError):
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


# Writes one board brief's script (``simone.board_script_job.write_board_script``).
BoardScriptWriter = Callable[[str], None]


@dataclass(frozen=True)
class _QueuedJob:
    """What shutdown does for a job it cancelled before it started."""

    brief_id: str
    when_cancelled: Callable[[], None]


class _Pool:
    """The worker pool, created in the lifespan and shut down when the app stops. Research runs
    and script jobs share it.

    ``submitted`` maps each queued or running future to its job, so the jobs that shutdown
    cancels before they start get their own cancel action: a research run marks its brief
    ``interrupted``, a script job marks only its script failed.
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


def _interrupt_dead_videos(session_factory: SessionFactory) -> None:
    """At startup: a video still ``making`` died with an earlier server or a stopped
    ``make_video`` command. It is marked failed ("Interrupted") at the step it was on, so Retry
    picks up from there. Best effort, as above."""
    try:
        with session_factory() as session:
            interrupted = interrupt_making_videos(session)
    except Exception:
        logger.exception("could not mark interrupted videos at startup")
        return
    if interrupted:
        logger.warning("marked %d videos interrupted at startup", len(interrupted))


def _run_in_background(name: str, check: Callable[[], None]) -> None:
    """Run a startup check on its own thread, so it never delays startup or stops the server."""

    def run_and_log_failure() -> None:
        try:
            check()
        except Exception:
            logger.warning("startup check %s failed", name, exc_info=True)

    threading.Thread(target=run_and_log_failure, name=name, daemon=True).start()


def create_app(
    *,
    settings: Settings,
    session_factory: SessionFactory,
    runner: PipelineRunner,
    script_writer: BoardScriptWriter,
    on_startup: Callable[[], None] | None = None,
    on_shutdown: Callable[[], None] | None = None,
) -> FastAPI:
    """The API. ``runner`` runs research for one brief; ``script_writer`` writes one board
    brief's script. Both run on the one worker pool. ``on_startup`` runs once in the background
    after the startup sweeps (the scriptwriter prompt warning); ``on_shutdown`` runs after the
    pool has finished (sending Langfuse data)."""
    pool = _Pool()

    def write_script_never_raising(brief_id: str) -> None:
        try:
            script_writer(brief_id)
        except Exception:
            logger.exception("script job for brief %s crashed", brief_id)
            _fail_script(session_factory, brief_id, WENT_WRONG_REASON)

    def submit_script_job(executor: ThreadPoolExecutor, brief_id: str) -> None:
        """Queue the script job of a brief whose script is ``writing``. Raises ``RuntimeError``
        when the pool has been shut down."""
        pool.submit(
            executor,
            lambda: write_script_never_raising(brief_id),
            _QueuedJob(
                brief_id,
                when_cancelled=lambda: _fail_script(
                    session_factory, brief_id, SCRIPT_INTERRUPTED_REASON
                ),
            ),
        )

    def queue_script_if_waiting(brief_id: str) -> None:
        """After a research run: a passed board brief was saved with a ``writing`` script row
        (same transaction), so submit its job. If the server is shutting down, or the check for
        that row fails, the script is marked failed ("Interrupted") so Retry shows, and the brief
        is left alone."""
        try:
            with session_factory() as session:
                waiting = has_writing_script(session, brief_id)
        except Exception:
            logger.exception("could not check for a script waiting on brief %s", brief_id)
            # Guarded: only a row still ``writing`` is failed; a brief with no script is untouched.
            _fail_script(session_factory, brief_id, SCRIPT_INTERRUPTED_REASON)
            return
        if not waiting:
            return
        executor = pool.executor
        if executor is None:
            _fail_script(session_factory, brief_id, SCRIPT_INTERRUPTED_REASON)
            return
        try:
            submit_script_job(executor, brief_id)
        except RuntimeError:  # the pool was shut down meanwhile
            _fail_script(session_factory, brief_id, SCRIPT_INTERRUPTED_REASON)

    def research_then_queue_script(brief_id: str, topic: str) -> None:
        """Run one pipeline; whatever happens, never let it escape the worker thread. Then queue
        the brief's script if it passed, even when the run crashed after saving."""
        try:
            runner(brief_id, topic)
        except Exception:
            logger.exception("pipeline run %s crashed", brief_id)
        queue_script_if_waiting(brief_id)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        del app
        _interrupt_dead_runs(session_factory)  # before any run of this server can start
        _interrupt_dead_scripts(session_factory)
        _interrupt_dead_videos(session_factory)
        pool.executor = ThreadPoolExecutor(
            max_workers=settings.max_concurrent_runs, thread_name_prefix="simone-run"
        )
        if on_startup is not None:
            _run_in_background("simone-startup-check", on_startup)
        try:
            yield
        finally:
            executor, pool.executor = pool.executor, None
            executor.shutdown(wait=True, cancel_futures=True)  # jobs already executing finish
            for cancelled in pool.take_cancelled():
                cancelled.when_cancelled()
            if on_shutdown is not None:
                on_shutdown()  # after the jobs finish, so their Langfuse data is sent

    app = _SimoneAPI(title="Simone", lifespan=lifespan)
    # The board runs on another address; browsers need the API to allow it. Only the configured
    # origins, and only what the board uses (a JSON POST is preflighted for Content-Type).
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type"],
    )
    app.add_exception_handler(RequestValidationError, _on_validation_error)
    app.add_exception_handler(StarletteHTTPException, _on_http_error)
    app.add_exception_handler(Exception, _on_unexpected_error)

    @app.post(
        "/briefs",
        status_code=202,
        response_model=CreateBriefResponse,
        responses={400: {"model": ErrorOut}, 503: {"model": ErrorOut}},
    )
    def post_brief(body: CreateBriefRequest) -> CreateBriefResponse:
        executor = pool.executor
        if executor is None:
            raise HTTPException(status_code=503, detail="server is not running")
        with session_factory() as session:
            brief_id = create_running_brief(
                session, topic=body.topic, origin="api", forced=body.force
            )
        try:
            pool.submit(
                executor,
                lambda: research_then_queue_script(brief_id, body.topic),
                _QueuedJob(
                    brief_id, when_cancelled=lambda: _mark_interrupted(session_factory, brief_id)
                ),
            )
        except RuntimeError:  # the executor was shut down after the row was inserted
            _mark_interrupted(session_factory, brief_id)
            raise HTTPException(status_code=503, detail="server is shutting down") from None
        return CreateBriefResponse(id=brief_id, status="running")

    @app.post(
        "/briefs/{brief_id}/script",
        status_code=202,
        response_model=WriteScriptResponse,
        responses={404: {"model": ErrorOut}, 409: {"model": ErrorOut}, 503: {"model": ErrorOut}},
    )
    def post_script(brief_id: str) -> WriteScriptResponse:
        """Write the script of a passed board brief that has none, or whose script failed (the
        board's "Write script" and Retry buttons)."""
        executor = pool.executor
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
            submit_script_job(executor, brief_id)
        except RuntimeError:  # the executor was shut down after the row was written
            _fail_script(session_factory, brief_id, SCRIPT_INTERRUPTED_REASON)
            raise HTTPException(status_code=503, detail="server is shutting down") from None
        return WriteScriptResponse(id=brief_id, script_status="writing")

    @app.get(
        "/briefs/{brief_id}",
        response_model=BriefOut,
        responses={404: {"model": ErrorOut}},
    )
    def get_one(brief_id: str) -> BriefOut:
        with session_factory() as session:
            record = get_brief(session, brief_id)
            source_urls = get_source_urls(session, brief_id) if record is not None else {}
            script = get_script_for_brief(session, brief_id) if record is not None else None
        if record is None:
            raise HTTPException(status_code=404, detail="not found")
        return BriefOut.from_record(record, source_urls, script)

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
        prompts=LangfusePromptSource(llm.langfuse),  # fetched per run; no local fallback
        gate=build_gate_factory(settings, llm),
        tracer=LangfuseTracer(llm.langfuse),  # the client LLMClient configured, not a second one
    )
    return BuiltRunner(run=make_runner(deps), flush=llm.flush, langfuse=llm.langfuse)


@dataclass(frozen=True)
class BuiltScriptWriter:
    write: BoardScriptWriter
    flush: Callable[[], None]
    warn_if_prompt_differs: Callable[[], None]  # the startup warning (ADR 0039, amended)
    model: str


def build_board_script_writer(settings: Settings, factory: SessionFactory) -> BuiltScriptWriter:
    """The board's script job, with a second LLM client on the scriptwriter's pins, and its
    Langfuse client for the prompt and the ``simone-write-script`` traces (so the model call
    nests under its trace). No network calls."""
    llm = LLMClient(settings, SCRIPTWRITER_PINS, tracing_enabled=True)
    deps = BoardScriptJobDeps(
        sessions=factory,
        llm_client=llm,
        prompts=LangfusePromptSource(llm.langfuse),  # production, fetched at every job
        tracer=LangfuseScriptTracer(llm.langfuse),
        model=SCRIPTWRITER_PINS.steps["write_script"].model,
    )
    return BuiltScriptWriter(
        write=lambda brief_id: write_board_script(brief_id, deps),
        flush=llm.flush,
        warn_if_prompt_differs=lambda: warn_if_scriptwriter_prompt_differs(llm.langfuse),
        model=deps.model,
    )


def _build(settings: Settings) -> FastAPI:
    factory = session_factory(make_engine(settings.database_url))
    research = build_pipeline_runner(settings, factory)
    scripts = build_board_script_writer(settings, factory)

    def flush_both() -> None:
        research.flush()
        scripts.flush()

    return create_app(
        settings=settings,
        session_factory=factory,
        runner=research.run,
        script_writer=scripts.write,
        on_startup=scripts.warn_if_prompt_differs,
        on_shutdown=flush_both,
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
    """Load settings (environment, then ``.env``) and serve on 127.0.0.1 only."""
    logging.basicConfig(level=logging.INFO)
    try:
        port = load_settings_from_env().port
        app = build_app()
    except ConfigError as error:
        raise SystemExit(f"configuration error: {error}") from None
    uvicorn.run(app, host=HOST, port=port)


if __name__ == "__main__":
    main()
