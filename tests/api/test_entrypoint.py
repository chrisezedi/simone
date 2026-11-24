"""The uvicorn entry point builds the app from environment variables."""

import pytest
from fastapi import FastAPI

from simone.api.app import build_app_from_environ, build_pipeline_runner
from simone.config import ConfigError, load_settings
from simone.db.connection import make_engine, session_factory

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
