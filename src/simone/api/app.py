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
from starlette.exceptions import HTTPException as StarletteHTTPException

from simone.api.models import (
    TOPIC_ERROR,
    BriefListOut,
    BriefOut,
    BriefSummaryOut,
    CreateBriefRequest,
    CreateBriefResponse,
    ErrorOut,
)
from simone.config import (
    JUDGE_PINS,
    PINS,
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
from simone.llm.client import LLMClient
from simone.pipeline.gate import GateFactory, GateJudges
from simone.pipeline.jev import JevClient
from simone.pipeline.prompt_store import FetchedPrompt, LangfusePromptSource
from simone.pipeline.run import PipelineDeps, PipelineRunner, make_runner
from simone.search.exa_search import ExaSearch
from simone.tracing import LangfuseTracer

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


def _run_guarded(runner: PipelineRunner, brief_id: str, topic: str) -> None:
    """Run one pipeline; whatever happens, never let it escape the worker thread."""
    try:
        runner(brief_id, topic)
    except Exception:
        logger.exception("pipeline run %s crashed", brief_id)


class _Pool:
    """The worker pool, created in the lifespan and shut down when the app stops.

    ``submitted`` maps each queued or running future to its brief, so the runs that shutdown
    cancels before they start can be marked ``interrupted``.
    """

    def __init__(self) -> None:
        self.executor: ThreadPoolExecutor | None = None
        self.lock = threading.Lock()
        self.submitted: dict[Future[None], str] = {}

    def submit(
        self, executor: ThreadPoolExecutor, runner: PipelineRunner, brief_id: str, topic: str
    ) -> None:
        """Submit and record under one lock, so shutdown never misses a run it cancelled."""
        with self.lock:
            future = executor.submit(_run_guarded, runner, brief_id, topic)
            self.submitted[future] = brief_id
        future.add_done_callback(self._forget)

    def _forget(self, future: Future[None]) -> None:
        if future.cancelled():
            return  # kept: shutdown marks these briefs interrupted
        with self.lock:
            self.submitted.pop(future, None)

    def take_cancelled(self) -> list[str]:
        with self.lock:
            cancelled = [bid for fut, bid in self.submitted.items() if fut.cancelled()]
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


def create_app(
    *,
    settings: Settings,
    session_factory: SessionFactory,
    runner: PipelineRunner,
    on_shutdown: Callable[[], None] | None = None,
) -> FastAPI:
    pool = _Pool()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        del app
        _interrupt_dead_runs(session_factory)  # before any run of this server can start
        pool.executor = ThreadPoolExecutor(
            max_workers=settings.max_concurrent_runs, thread_name_prefix="simone-run"
        )
        try:
            yield
        finally:
            executor, pool.executor = pool.executor, None
            executor.shutdown(wait=True, cancel_futures=True)  # runs already executing finish
            for brief_id in pool.take_cancelled():
                _mark_interrupted(session_factory, brief_id)
            if on_shutdown is not None:
                on_shutdown()  # after the runs finish, so their Langfuse data is sent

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
            pool.submit(executor, runner, brief_id, body.topic)
        except RuntimeError:  # the executor was shut down after the row was inserted
            _mark_interrupted(session_factory, brief_id)
            raise HTTPException(status_code=503, detail="server is shutting down") from None
        return CreateBriefResponse(id=brief_id, status="running")

    @app.get(
        "/briefs/{brief_id}",
        response_model=BriefOut,
        responses={404: {"model": ErrorOut}},
    )
    def get_one(brief_id: str) -> BriefOut:
        with session_factory() as session:
            record = get_brief(session, brief_id)
            source_urls = get_source_urls(session, brief_id) if record is not None else {}
        if record is None:
            raise HTTPException(status_code=404, detail="not found")
        return BriefOut.from_record(record, source_urls)

    @app.get("/briefs", response_model=BriefListOut, responses={400: {"model": ErrorOut}})
    def list_all(
        status: Status | None = None,
        passed: bool | None = None,
        origin: Origin = "api",
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: str | None = None,
    ) -> BriefListOut:
        with session_factory() as session:
            page = list_briefs(
                session, status=status, passed=passed, origin=origin, limit=limit, cursor=cursor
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


def _build(settings: Settings) -> FastAPI:
    factory = session_factory(make_engine(settings.database_url))
    built = build_pipeline_runner(settings, factory)
    return create_app(
        settings=settings, session_factory=factory, runner=built.run, on_shutdown=built.flush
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
