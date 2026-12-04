"""The uvicorn entry point builds the app from environment variables."""

import pytest
from fastapi import FastAPI

from simone.api.app import (
    build_app_from_environ,
    build_board_script_writer,
    build_gate_factory,
    build_pipeline_runner,
)
from simone.config import JUDGE_PINS, PINS, SCRIPTWRITER_PINS, ConfigError, load_settings
from simone.db.connection import make_engine, session_factory
from simone.llm.client import LLMClient
from simone.pipeline.prompt_store import FetchedPrompt

REQUIRED = {
    "OPENROUTER_API_KEY": "or-key",
    "EXA_API_KEY": "exa-key",
    "LANGFUSE_PUBLIC_KEY": "pk",
    "LANGFUSE_SECRET_KEY": "sk",
    "LANGFUSE_BASE_URL": "https://cloud.langfuse.com",
    "DATABASE_URL": "postgresql://simone:simone@127.0.0.1:5433/simone",
}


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
