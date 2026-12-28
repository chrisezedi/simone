"""The prompt sources (Langfuse, and the repository's files): each returns name/version/text and
turns every failure into one error."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import httpx
import pytest
from langfuse.api import NotFoundError, Prompt_Chat, Prompt_Text
from langfuse.api.core.api_error import ApiError
from langfuse.model import ChatPromptClient, TextPromptClient

from core.local_prompt_source import LocalPromptSource
from core.prompt_store import (
    CROSS_CHECK_PROMPT,
    EXTRACT_PROMPT,
    REFLECT_PROMPT,
    REVISE_FOR_MAIN_ANSWER_PROMPT,
    REVISE_PROMPT,
    WAITS_BEFORE_TRYING_AGAIN_SECONDS,
    FetchedPrompt,
    LangfusePromptSource,
    PromptUnavailableError,
)


def text_client(name: str, version: int, text: str) -> TextPromptClient:
    return TextPromptClient(
        Prompt_Text(
            name=name,
            version=version,
            prompt=text,
            config={},
            labels=["production"],
            tags=[],
            commit_message=None,
        )
    )


@dataclass
class FakeLangfuse:
    result: TextPromptClient | ChatPromptClient | None = None
    error: Exception | None = None
    errors_before_answering: list[Exception] = field(default_factory=list)
    calls: list[tuple[str, str | None, str]] = field(default_factory=list)
    cache_ttls: list[int | None] = field(default_factory=list)
    versions: list[int | None] = field(default_factory=list)

    def get_prompt(
        self,
        name: str,
        *,
        version: int | None = None,
        label: str | None = None,
        type: Literal["text"] = "text",
        cache_ttl_seconds: int | None = None,
    ) -> TextPromptClient | ChatPromptClient:
        self.calls.append((name, label, type))
        self.versions.append(version)
        self.cache_ttls.append(cache_ttl_seconds)
        if self.errors_before_answering:
            raise self.errors_before_answering.pop(0)
        if self.error is not None:
            raise self.error
        assert self.result is not None
        return self.result


def test_prompt_names() -> None:
    assert (REFLECT_PROMPT, REVISE_PROMPT) == ("simone/reflect", "simone/revise")
    assert REVISE_FOR_MAIN_ANSWER_PROMPT == "simone/revise_for_main_answer"
    assert (EXTRACT_PROMPT, CROSS_CHECK_PROMPT) == ("simone/extract", "simone/cross_check")


def test_returns_name_version_and_text_of_the_production_text_prompt() -> None:
    fake = FakeLangfuse(result=text_client("simone/reflect", 3, "Review {{criteria}}"))
    fetched = LangfusePromptSource(fake).get("simone/reflect")
    assert fetched == FetchedPrompt(name="simone/reflect", version=3, text="Review {{criteria}}")
    assert fake.calls == [("simone/reflect", "production", "text")]


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (NotFoundError(body="secret body"), "NotFoundError 404"),
        (httpx.ConnectError("boom with secret"), "ConnectError"),
        (RuntimeError("anything"), "RuntimeError"),
    ],
)
def test_any_fetch_error_becomes_prompt_unavailable(error: Exception, reason: str) -> None:
    source = LangfusePromptSource(FakeLangfuse(error=error), sleep=lambda seconds: None)
    with pytest.raises(PromptUnavailableError) as caught:
        source.get("simone/revise")
    detail = caught.value.error_detail()
    assert detail == f"prompts: could not fetch simone/revise from Langfuse ({reason})"
    assert "secret" not in detail
    assert caught.value.__cause__ is error


def test_a_chat_prompt_is_unavailable() -> None:
    chat = ChatPromptClient(
        Prompt_Chat(
            name="simone/reflect",
            version=1,
            prompt=[],
            config={},
            labels=["production"],
            tags=[],
            commit_message=None,
        )
    )
    with pytest.raises(PromptUnavailableError) as caught:
        LangfusePromptSource(FakeLangfuse(result=chat)).get("simone/reflect")
    assert caught.value.error_detail() == (
        "prompts: could not fetch simone/reflect from Langfuse (not a text prompt)"
    )


def test_fetches_fresh_every_time_so_an_outage_stops_the_run() -> None:
    """Owner decision: Langfuse unreachable must stop the run. The SDK cache would serve a stale
    copy during an outage, so caching is turned off (also makes edits take effect at once)."""
    langfuse = FakeLangfuse(result=text_client(REFLECT_PROMPT, 1, "text"))
    LangfusePromptSource(langfuse).get(REFLECT_PROMPT)
    assert langfuse.cache_ttls == [0]


def test_get_version_fetches_exactly_that_version_by_version_not_label() -> None:
    """ADR 0012: the judge's prompt is locked by version, so moving a label changes nothing."""
    fake = FakeLangfuse(result=text_client("simone/judge-true", 1, "Judge it."))
    fetched = LangfusePromptSource(fake).get_version("simone/judge-true", 1)
    assert fetched == FetchedPrompt(name="simone/judge-true", version=1, text="Judge it.")
    assert fake.calls == [("simone/judge-true", None, "text")]
    assert (fake.versions, fake.cache_ttls) == ([1], [0])


def test_get_version_refuses_a_different_version_than_asked() -> None:
    fake = FakeLangfuse(result=text_client("simone/judge-true", 2, "Judge it."))
    with pytest.raises(PromptUnavailableError) as caught:
        LangfusePromptSource(fake).get_version("simone/judge-true", 1)
    assert caught.value.error_detail() == (
        "prompts: could not fetch simone/judge-true from Langfuse (got version 2, not 1)"
    )


def test_get_version_fetch_errors_become_prompt_unavailable() -> None:
    source = LangfusePromptSource(FakeLangfuse(error=NotFoundError(body="secret")))
    with pytest.raises(PromptUnavailableError) as caught:
        source.get_version("simone/judge-true", 1)
    assert "NotFoundError 404" in caught.value.error_detail()


def test_a_passing_failure_is_tried_again_after_a_wait() -> None:
    fake = FakeLangfuse(
        result=text_client("video/check", 2, "Check it."),
        errors_before_answering=[httpx.ConnectError("blip"), ApiError(status_code=503, body="")],
    )
    waits: list[float] = []
    fetched = LangfusePromptSource(fake, sleep=waits.append).get_version("video/check", 2)
    assert fetched.text == "Check it."
    assert waits == list(WAITS_BEFORE_TRYING_AGAIN_SECONDS)


def test_a_prompt_that_still_cant_be_fetched_after_three_tries_stops_the_run() -> None:
    fake = FakeLangfuse(error=httpx.ConnectError("down"))
    with pytest.raises(PromptUnavailableError):
        LangfusePromptSource(fake, sleep=lambda seconds: None).get("simone/revise")
    assert len(fake.calls) == 3


def test_a_missing_prompt_is_not_tried_again() -> None:
    fake = FakeLangfuse(error=NotFoundError(body="none"))
    with pytest.raises(PromptUnavailableError):
        LangfusePromptSource(fake, sleep=lambda seconds: None).get_version("video/check", 9)
    assert len(fake.calls) == 1


# --- prompts read from the repository's files (SIMONE_USE_LOCAL_PROMPTS) -------------------


def make_prompts_folder(prompts_folder: Path) -> Path:
    (prompts_folder / "reflect.md").write_bytes(b"Review {{criteria}}\r\n")
    (prompts_folder / "scriptwriter").mkdir()
    (prompts_folder / "scriptwriter" / "write_script.md").write_bytes(b"Write a script.")
    return prompts_folder


def test_a_local_prompt_is_the_files_exact_text_as_version_0(tmp_path: Path) -> None:
    source = LocalPromptSource(make_prompts_folder(tmp_path))
    assert source.get("simone/reflect") == FetchedPrompt(
        name="simone/reflect", version=0, text="Review {{criteria}}\r\n"
    )
    assert source.get("scriptwriter/write_script").text == "Write a script."


def test_local_prompts_are_read_once_when_the_source_is_built(tmp_path: Path) -> None:
    source = LocalPromptSource(make_prompts_folder(tmp_path))
    (tmp_path / "reflect.md").write_text("Edited after startup.")
    assert source.get("simone/reflect").text == "Review {{criteria}}\r\n"


def test_a_prompt_without_a_local_file_is_unavailable(tmp_path: Path) -> None:
    source = LocalPromptSource(make_prompts_folder(tmp_path))
    with pytest.raises(PromptUnavailableError) as raised:
        source.get("simone/unknown")
    assert raised.value.error_detail() == (
        "prompts: could not fetch simone/unknown from the prompts folder (no such file)"
    )
