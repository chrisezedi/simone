"""The startup warning when the scriptwriter's prompt file differs from Langfuse production.

The server never refuses to start over it (ADR 0039, amended): board scripts use production."""

import logging
from pathlib import Path

import pytest

from simone.scriptwriter_prompt_warning import warn_if_scriptwriter_prompt_differs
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
        warn_if_scriptwriter_prompt_differs(langfuse, prompts_folder(tmp_path, "Write a script."))
    assert caplog.text == ""


def test_a_differing_prompt_logs_a_warning_naming_it(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    langfuse = FakeLangfuse(live={PROMPT_NAME: (4, "Old text.")})
    with caplog.at_level(logging.WARNING):
        warn_if_scriptwriter_prompt_differs(langfuse, prompts_folder(tmp_path, "New text."))
    assert PROMPT_NAME in caplog.text
    assert "production" in caplog.text


def test_langfuse_down_logs_a_warning_and_never_raises(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    langfuse = FakeLangfuse(get_error=RuntimeError("secret detail"))
    with caplog.at_level(logging.WARNING):
        warn_if_scriptwriter_prompt_differs(langfuse, prompts_folder(tmp_path, "x"))
    assert "couldn't compare" in caplog.text
    assert "secret detail" not in caplog.text
