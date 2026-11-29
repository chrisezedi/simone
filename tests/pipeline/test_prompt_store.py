"""LangfusePromptSource: returns name/version/text, turns every failure into one error."""

from dataclasses import dataclass, field
from typing import Literal

import httpx
import pytest
from langfuse.api import NotFoundError, Prompt_Chat, Prompt_Text
from langfuse.model import ChatPromptClient, TextPromptClient

from simone.pipeline.prompt_store import (
    CROSS_CHECK_PROMPT,
    EXTRACT_PROMPT,
    REFLECT_PROMPT,
    REVISE_PROMPT,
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
        if self.error is not None:
            raise self.error
        assert self.result is not None
        return self.result


def test_prompt_names() -> None:
    assert (REFLECT_PROMPT, REVISE_PROMPT) == ("simone/reflect", "simone/revise")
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
    source = LangfusePromptSource(FakeLangfuse(error=error))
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
