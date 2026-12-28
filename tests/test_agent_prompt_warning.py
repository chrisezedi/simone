"""The startup warning when an agent's prompt file differs from Langfuse production (the
scriptwriter's and the publisher's).

The server never refuses to start over it (ADR 0039, amended): board scripts and post drafts use
production."""

import logging
from pathlib import Path

import pytest

from core.agent_prompt_warning import warn_if_agent_prompt_differs
from core.prompt_sync import PUBLISHER_AGENT_NAME, SCRIPTWRITER_AGENT_NAME
from tests.test_prompt_sync import FakeLangfuse

PROMPT_NAME = "scriptwriter/write_script"


def prompts_folder(tmp_path: Path, text: str) -> Path:
    folder = tmp_path / "prompts"
    (folder / "scriptwriter").mkdir(parents=True)
    (folder / "scriptwriter" / "write_script.md").write_text(text, encoding="utf-8")
    return folder


def test_a_matching_prompt_logs_nothing(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    langfuse = FakeLangfuse(live={PROMPT_NAME: (4, "Write a script.")})
    with caplog.at_level(logging.WARNING):
        warn_if_agent_prompt_differs(
            langfuse, SCRIPTWRITER_AGENT_NAME, prompts_folder(tmp_path, "Write a script.")
        )
    assert caplog.text == ""


def test_a_differing_prompt_logs_a_warning_naming_it(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    langfuse = FakeLangfuse(live={PROMPT_NAME: (4, "Old text.")})
    with caplog.at_level(logging.WARNING):
        warn_if_agent_prompt_differs(
            langfuse, SCRIPTWRITER_AGENT_NAME, prompts_folder(tmp_path, "New text.")
        )
    assert PROMPT_NAME in caplog.text
    assert "scriptwriter prompts in Langfuse don't match" in caplog.text


def test_langfuse_down_logs_a_warning_and_never_raises(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    langfuse = FakeLangfuse(get_error=RuntimeError("secret detail"))
    with caplog.at_level(logging.WARNING):
        warn_if_agent_prompt_differs(
            langfuse, SCRIPTWRITER_AGENT_NAME, prompts_folder(tmp_path, "x")
        )
    assert "couldn't compare" in caplog.text
    assert "secret detail" not in caplog.text


def publisher_prompts_folder(tmp_path: Path, text: str) -> Path:
    folder = tmp_path / "prompts"
    (folder / "publisher").mkdir(parents=True)
    (folder / "publisher" / "write_post.md").write_text(text, encoding="utf-8")
    return folder


def test_a_differing_publisher_prompt_logs_a_warning_naming_it_and_the_agent(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    langfuse = FakeLangfuse(live={"publisher/write_post": (2, "Old text.")})
    with caplog.at_level(logging.WARNING):
        warn_if_agent_prompt_differs(
            langfuse, PUBLISHER_AGENT_NAME, publisher_prompts_folder(tmp_path, "New text.")
        )
    assert "publisher/write_post" in caplog.text
    assert "publisher prompts in Langfuse don't match" in caplog.text
    assert "scriptwriter" not in caplog.text


def test_a_matching_publisher_prompt_logs_nothing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    langfuse = FakeLangfuse(live={"publisher/write_post": (2, "Same.")})
    with caplog.at_level(logging.WARNING):
        warn_if_agent_prompt_differs(
            langfuse, PUBLISHER_AGENT_NAME, publisher_prompts_folder(tmp_path, "Same.")
        )
    assert caplog.text == ""
