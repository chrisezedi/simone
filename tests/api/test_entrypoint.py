"""The uvicorn entry point builds the app from environment variables."""

from collections.abc import Callable

import pytest
from fastapi import FastAPI

from agents.publisher.post_draft_job import PostDraftJobDeps
from agents.research.pipeline.run_context import PipelineDeps
from core.api.app import (
    BuiltPostDraftWriter,
    BuiltScriptWriter,
    build_app_from_environ,
    build_board_post_draft_writer,
    build_board_script_writer,
    build_gate_factory,
    build_pipeline_runner,
    main,
)
from core.board_script_job import BoardScriptJobDeps
from core.config import (
    JUDGE_PINS,
    PINS,
    SCRIPTWRITER_PINS,
    ConfigError,
    Settings,
    load_settings,
)
from core.db.connection import SessionFactory, make_engine, session_factory
from core.llm.client import LLMClient
from core.local_prompt_source import LocalPromptSource
from core.prompt_store import FetchedPrompt, PromptFetcher, PromptSource
from core.repository_checked_prompt_source import RepositoryCheckedPromptSource
from tests.local_prompt_mode import no_langfuse_in_this_process, settings_without_langfuse

REQUIRED = {
    "OPENROUTER_API_KEY": "or-key",
    "EXA_API_KEY": "exa-key",
    "LANGFUSE_PUBLIC_KEY": "pk",
    "LANGFUSE_SECRET_KEY": "sk",
    "LANGFUSE_BASE_URL": "https://cloud.langfuse.com",
    "DATABASE_URL": "postgresql://simone:simone@127.0.0.1:5433/simone",
}


def unused_database() -> SessionFactory:
    """A session factory these tests never open."""
    return session_factory(make_engine(REQUIRED["DATABASE_URL"]))


def test_build_app_from_environ_returns_fastapi_app() -> None:
    assert isinstance(build_app_from_environ(REQUIRED), FastAPI)


def test_build_app_from_environ_names_missing_variable() -> None:
    environ = {k: v for k, v in REQUIRED.items() if k != "EXA_API_KEY"}
    with pytest.raises(ConfigError, match="EXA_API_KEY"):
        build_app_from_environ(environ)


def test_build_app_from_environ_wires_the_real_runner_without_network() -> None:
    runner = build_pipeline_runner(
        load_settings(REQUIRED), session_factory(make_engine(REQUIRED["DATABASE_URL"]))
    )
    assert callable(runner.run)
    assert callable(runner.flush)


def test_the_gate_judges_share_the_pipeline_llm_and_the_locked_judge_pin() -> None:
    settings = load_settings(REQUIRED)
    llm = LLMClient(settings, PINS, tracing_enabled=False)
    prompt = FetchedPrompt(name="simone/judge-true", version=1, text="Judge.")
    judges = build_gate_factory(settings, llm)(prompt)
    assert judges.llm is llm
    assert judges.prompt == prompt
    assert judges.m3_pin == PINS.steps["judge_true"] == JUDGE_PINS.steps["judge_true"]
    assert judges.jev_model == "typesafe/jev-1.14"


def test_the_board_script_writer_has_its_own_client_with_the_scriptwriter_pins() -> None:
    settings = load_settings(REQUIRED)
    built = build_board_script_writer(
        settings, session_factory(make_engine(REQUIRED["DATABASE_URL"]))
    )
    assert callable(built.write)
    assert callable(built.flush)
    assert callable(built.warn_if_prompt_differs)
    assert built.model == SCRIPTWRITER_PINS.steps["write_script"].model


# --- local prompts (SIMONE_USE_LOCAL_PROMPTS) ------------------------------------------------


@pytest.mark.parametrize(
    ("build_writer", "job_name"),
    [
        (build_board_script_writer, "write_board_script"),
        (build_board_post_draft_writer, "write_board_post_draft"),
    ],
)
def test_board_writing_jobs_read_local_prompts_and_skip_the_langfuse_comparison(
    build_writer: Callable[[Settings, SessionFactory], BuiltScriptWriter | BuiltPostDraftWriter],
    job_name: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sources_given_to_jobs: list[object] = []
    compared_with_langfuse: list[str] = []

    def record_job(brief_id: str, deps: BoardScriptJobDeps | PostDraftJobDeps) -> None:
        sources_given_to_jobs.append(deps.prompts)

    def record_comparison(prompt_fetcher: PromptFetcher, agent_name: str) -> None:
        compared_with_langfuse.append(agent_name)

    monkeypatch.setattr(f"core.api.app.{job_name}", record_job)
    monkeypatch.setattr("core.api.app.warn_if_agent_prompt_differs", record_comparison)

    with no_langfuse_in_this_process(monkeypatch):
        built = build_writer(settings_without_langfuse(), unused_database())
        built.write("brief")
        built.warn_if_prompt_differs()
    assert isinstance(sources_given_to_jobs[0], LocalPromptSource)
    assert compared_with_langfuse == []

    built = build_writer(load_settings(REQUIRED), unused_database())
    built.write("brief")
    built.warn_if_prompt_differs()
    assert isinstance(sources_given_to_jobs[1], RepositoryCheckedPromptSource)
    assert len(compared_with_langfuse) == 1


def test_research_reads_local_prompts(monkeypatch: pytest.MonkeyPatch) -> None:
    sources_given_to_runs: list[PromptSource] = []

    def record_runner(deps: PipelineDeps) -> Callable[[str, str], None]:
        sources_given_to_runs.append(deps.prompts)
        return lambda brief_id, topic: None

    monkeypatch.setattr("core.api.app.make_runner", record_runner)
    with no_langfuse_in_this_process(monkeypatch):
        build_pipeline_runner(settings_without_langfuse(), unused_database())
    assert isinstance(sources_given_to_runs[0], LocalPromptSource)


@pytest.mark.parametrize("host", ["127.0.0.1", "0.0.0.0"])
def test_the_server_listens_on_the_configured_address(
    host: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    listened_on: list[tuple[str, int]] = []
    settings = load_settings({**REQUIRED, "SIMONE_HOST": host, "SIMONE_PORT": "8123"})

    def record_listening(app: FastAPI, *, host: str, port: int) -> None:
        listened_on.append((host, port))

    def keep_the_logs_as_they_are(*pretend_urls: str | None) -> None:
        return None

    monkeypatch.setattr("core.api.app.load_settings_from_env", lambda: settings)
    monkeypatch.setattr("core.api.app.build_app", FastAPI)
    monkeypatch.setattr("core.api.app.install_secret_free_logs", keep_the_logs_as_they_are)
    monkeypatch.setattr("core.api.app.uvicorn.run", record_listening)
    main()
    assert listened_on == [(host, 8123)]
