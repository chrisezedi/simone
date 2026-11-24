"""The HTTP API. ``create_app`` takes its dependencies so tests control what runs in the background.

Start it (localhost only)::

    uv run --env-file .env simone
"""

import logging
from collections.abc import AsyncIterator, Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from simone.api.models import (
    TOPIC_ERROR,
    BriefListOut,
    BriefOut,
    BriefSummaryOut,
    CreateBriefRequest,
    CreateBriefResponse,
    ErrorOut,
    VerdictOut,
)
from simone.config import PINS, ConfigError, Settings, load_settings, load_settings_from_env
from simone.db.briefs_repo import (
    Origin,
    Status,
    create_running_brief,
    get_brief,
    list_briefs,
)
from simone.db.connection import SessionFactory, make_engine, session_factory
from simone.llm.client import LLMClient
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


def _run_guarded(runner: PipelineRunner, brief_id: str, topic: str) -> None:
    """Run one pipeline; whatever happens, never let it escape the worker thread."""
    try:
        runner(brief_id, topic)
    except Exception:
        logger.exception("pipeline run %s crashed", brief_id)


class _Pool:
    """The worker pool, created in the lifespan and shut down when the app stops."""

    def __init__(self) -> None:
        self.executor: ThreadPoolExecutor | None = None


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
        pool.executor = ThreadPoolExecutor(
            max_workers=settings.max_concurrent_runs, thread_name_prefix="simone-run"
        )
        try:
            yield
        finally:
            executor, pool.executor = pool.executor, None
            executor.shutdown(wait=True)
            if on_shutdown is not None:
                on_shutdown()  # after the runs finish, so their Langfuse data is sent

    app = FastAPI(title="Simone", lifespan=lifespan)
    app.add_exception_handler(RequestValidationError, _on_validation_error)
    app.add_exception_handler(StarletteHTTPException, _on_http_error)

    @app.post("/briefs", status_code=202, response_model=CreateBriefResponse)
    def post_brief(body: CreateBriefRequest) -> CreateBriefResponse:
        executor = pool.executor
        if executor is None:
            raise HTTPException(status_code=503, detail="server is not running")
        with session_factory() as session:
            brief_id = create_running_brief(
                session, topic=body.topic, origin="api", forced=body.force
            )
        executor.submit(_run_guarded, runner, brief_id, body.topic)
        return CreateBriefResponse(id=brief_id, status="running")

    @app.get(
        "/briefs/{brief_id}",
        response_model=BriefOut,
        responses={404: {"model": ErrorOut}},
    )
    def get_one(brief_id: str) -> BriefOut:
        with session_factory() as session:
            record = get_brief(session, brief_id)
        if record is None:
            raise HTTPException(status_code=404, detail="not found")
        return BriefOut(
            **BriefSummaryOut.model_validate(record, from_attributes=True).model_dump(),
            brief=record.brief,
            verdicts=[VerdictOut.from_row(v, record.brief) for v in record.verdicts],
        )

    @app.get("/briefs", response_model=BriefListOut)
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
            items=[
                BriefSummaryOut.model_validate(item, from_attributes=True) for item in page.items
            ],
            next_cursor=page.next_cursor,
        )

    return app


@dataclass(frozen=True)
class BuiltRunner:
    run: PipelineRunner
    flush: Callable[[], None]


def build_pipeline_runner(settings: Settings, factory: SessionFactory) -> BuiltRunner:
    """The real pipeline: LLMClient, a LangfuseTracer on its client, ExaSearch. No network calls."""
    llm = LLMClient(settings, PINS, tracing_enabled=True)
    search = ExaSearch(settings.exa_api_key, PINS)
    deps = PipelineDeps(
        llm=llm,
        search=search,
        sessions=factory,
        clock=lambda: datetime.now(UTC),
        pins=PINS,
        tracer=LangfuseTracer(llm.langfuse),  # the client LLMClient configured, not a second one
    )
    return BuiltRunner(run=make_runner(deps), flush=llm.flush)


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
