"""The LLM client with no Langfuse keys (local prompts): it works, traces nothing, never calls
Langfuse and stays quiet."""

import logging
import socket
from collections.abc import Iterator

import httpx2
import pytest

from core.config import PINS
from core.llm.client import LLMClient
from core.tracing import LangfuseTracer, Score
from tests.llm.test_client import Probe, completion, ok
from tests.local_prompt_mode import (
    LANGFUSE_VARIABLE_NAMES,
    no_langfuse_in_this_process,
    settings_without_langfuse,
)


@pytest.fixture(params=["variables absent", "variables blank"])
def connection_attempts_without_langfuse(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[list[str]]:
    """No Langfuse, and every attempt to open a connection is recorded and refused. Blank
    variables are what a ``.env`` file with empty keys gives a container."""
    attempts: list[str] = []

    def refuse_to_connect(*args: object, **kwargs: object) -> None:
        attempts.append(repr(args))
        raise OSError("no network in this test")

    with no_langfuse_in_this_process(monkeypatch):
        if request.param == "variables blank":
            for name in LANGFUSE_VARIABLE_NAMES:
                monkeypatch.setenv(name, "")
        monkeypatch.setattr(socket.socket, "connect", refuse_to_connect)
        monkeypatch.setattr(socket, "getaddrinfo", refuse_to_connect)
        yield attempts


def client_answering(times: int) -> LLMClient:
    replies = [ok(completion()) for _ in range(times)]
    transport = httpx2.MockTransport(lambda request: replies.pop(0))
    return LLMClient(
        settings_without_langfuse(), PINS, http_client=httpx2.Client(transport=transport)
    )


def test_calls_succeed_without_any_warning_or_call_to_langfuse(
    connection_attempts_without_langfuse: list[str], caplog: pytest.LogCaptureFixture
) -> None:
    client = client_answering(times=3)
    for _ in range(3):
        assert client.structured("plan", system="sys", user="usr", schema=Probe).label == "fruit"
    client.flush()
    assert [record.message for record in caplog.records if record.levelno >= logging.WARNING] == []
    assert connection_attempts_without_langfuse == []


def test_a_traced_run_has_no_trace_id_and_sends_nothing(
    connection_attempts_without_langfuse: list[str], caplog: pytest.LogCaptureFixture
) -> None:
    client = client_answering(times=1)
    tracer = LangfuseTracer(client.langfuse)
    with tracer.run(topic="t", origin="api", brief_id="b") as run:
        with run.stage("plan", "chain", input={"topic": "t"}) as stage:
            client.structured("plan", system="sys", user="usr", schema=Probe)
            stage.set_output({"done": True})
        assert run.trace_id is None
    tracer.send_scores("any", [Score("n", 1.0, "BOOLEAN", None, {}, "id")])
    client.flush()
    assert [record.message for record in caplog.records if record.levelno >= logging.WARNING] == []
    assert connection_attempts_without_langfuse == []
