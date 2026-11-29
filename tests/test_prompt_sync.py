"""prompt_sync: local prompt files compared with, and pushed to, Langfuse production. No network."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import pytest
from langfuse.api import NotFoundError, Prompt_Chat, Prompt_Text
from langfuse.model import ChatPromptClient, TextPromptClient

from simone.prompt_sync import (
    PromptStatus,
    PromptSyncError,
    PushResult,
    compare,
    local_prompts,
    push,
)

REPO_PROMPTS = Path(__file__).resolve().parent.parent / "prompts"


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


def chat_client(name: str) -> ChatPromptClient:
    return ChatPromptClient(
        Prompt_Chat(
            name=name,
            version=1,
            prompt=[],
            config={},
            labels=["production"],
            tags=[],
            commit_message=None,
        )
    )


@dataclass
class Created:
    name: str
    prompt: str
    labels: list[str]
    type: str
    commit_message: str | None


@dataclass
class FakeLangfuse:
    """Holds a production (version, text) per name; ``create_prompt`` adds a new version."""

    live: dict[str, tuple[int, str]] = field(default_factory=dict)
    get_error: Exception | None = None
    create_error: Exception | None = None
    store_as: str | None = None  # simulate the server storing different text than was sent
    chat: set[str] = field(default_factory=set)
    created: list[Created] = field(default_factory=list)
    fetches: list[tuple[str, str | None, str, int | None]] = field(default_factory=list)

    def get_prompt(
        self,
        name: str,
        *,
        version: int | None = None,
        label: str | None = None,
        type: Literal["text"] = "text",
        cache_ttl_seconds: int | None = None,
    ) -> TextPromptClient | ChatPromptClient:
        self.fetches.append((name, label, type, cache_ttl_seconds))
        if self.get_error is not None:
            raise self.get_error
        if name in self.chat:
            return chat_client(name)
        if name not in self.live:
            raise NotFoundError(body="not found")
        version, text = self.live[name]
        return text_client(name, version, text)

    def create_prompt(
        self,
        *,
        name: str,
        prompt: str,
        labels: list[str],
        type: Literal["text"],
        commit_message: str | None,
    ) -> TextPromptClient:
        self.created.append(Created(name, prompt, labels, type, commit_message))
        if self.create_error is not None:
            raise self.create_error
        version = self.live[name][0] + 1 if name in self.live else 1
        stored = prompt if self.store_as is None else self.store_as
        self.live[name] = (version, stored)
        return text_client(name, version, stored)


def write(folder: Path, files: dict[str, str]) -> Path:
    for filename, text in files.items():
        (folder / filename).write_bytes(text.encode("utf-8"))
    return folder


# local_prompts


def test_local_prompts_maps_each_md_file_to_a_simone_name(tmp_path: Path) -> None:
    folder = write(tmp_path, {"extract.md": "E\n", "cross_check.md": "X", "notes.txt": "no"})
    assert local_prompts(folder) == {"simone/cross_check": "X", "simone/extract": "E\n"}


def test_local_prompts_keeps_the_exact_bytes(tmp_path: Path) -> None:
    folder = write(tmp_path, {"reflect.md": "line one\r\nline two\n\n"})
    assert local_prompts(folder) == {"simone/reflect": "line one\r\nline two\n\n"}


def test_an_empty_folder_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(PromptSyncError, match="no prompt files"):
        local_prompts(tmp_path)


def test_the_repository_holds_the_five_langfuse_prompts() -> None:
    assert set(local_prompts(REPO_PROMPTS)) == {
        "simone/plan",
        "simone/extract",
        "simone/cross_check",
        "simone/reflect",
        "simone/revise",
    }


# compare


def test_compare_reports_match_difference_and_missing() -> None:
    client = FakeLangfuse(live={"simone/a": (3, "same"), "simone/b": (2, "old")})
    local = {"simone/a": "same", "simone/b": "new", "simone/c": "brand new"}
    assert compare(local, client) == [
        PromptStatus("simone/a", local_version_text_matches=True, live_version=3),
        PromptStatus("simone/b", local_version_text_matches=False, live_version=2),
        PromptStatus("simone/c", local_version_text_matches=False, live_version=None),
    ]


def test_compare_reads_production_without_the_cache() -> None:
    client = FakeLangfuse(live={"simone/a": (1, "x")})
    compare({"simone/a": "x"}, client)
    assert client.fetches == [("simone/a", "production", "text", 0)]


def test_compare_is_exact_about_whitespace() -> None:
    client = FakeLangfuse(live={"simone/a": (1, "text")})
    assert not compare({"simone/a": "text\n"}, client)[0].local_version_text_matches


def test_compare_lets_other_client_errors_through() -> None:
    client = FakeLangfuse(get_error=ConnectionError("refused"))
    with pytest.raises(ConnectionError):
        compare({"simone/a": "x"}, client)


def test_a_chat_prompt_under_the_name_is_an_error() -> None:
    client = FakeLangfuse(chat={"simone/a"})
    with pytest.raises(PromptSyncError, match="simone/a"):
        compare({"simone/a": "x"}, client)


# push


def test_push_creates_new_production_versions_for_changed_prompts_only() -> None:
    client = FakeLangfuse(live={"simone/a": (3, "same"), "simone/b": (2, "old")})
    local = {"simone/a": "same", "simone/b": "new", "simone/c": "brand new"}

    results = push(local, client, commit_message="abc1234")

    assert results == [
        PushResult("simone/a", outcome="unchanged", version=3),
        PushResult("simone/b", outcome="pushed", version=3),
        PushResult("simone/c", outcome="pushed", version=1),
    ]
    assert client.created == [
        Created("simone/b", "new", ["production"], "text", "abc1234"),
        Created("simone/c", "brand new", ["production"], "text", "abc1234"),
    ]


def test_push_rereads_production_after_each_push() -> None:
    client = FakeLangfuse()
    push({"simone/a": "x"}, client, commit_message="m")
    # one read to compare, one uncached read to verify
    assert client.fetches == [
        ("simone/a", "production", "text", 0),
        ("simone/a", "production", "text", 0),
    ]


def test_push_with_nothing_changed_creates_nothing() -> None:
    client = FakeLangfuse(live={"simone/a": (1, "x")})
    assert push({"simone/a": "x"}, client, commit_message="m") == [
        PushResult("simone/a", outcome="unchanged", version=1)
    ]
    assert client.created == []


def test_push_fails_when_production_does_not_hold_the_local_text_afterwards() -> None:
    client = FakeLangfuse(store_as="mangled")
    with pytest.raises(PromptSyncError, match="simone/a"):
        push({"simone/a": "x"}, client, commit_message="m")


def test_push_lets_a_create_error_through() -> None:
    client = FakeLangfuse(create_error=ConnectionError("refused"))
    with pytest.raises(ConnectionError):
        push({"simone/a": "x"}, client, commit_message="m")


def test_push_reports_each_result_as_it_goes() -> None:
    client = FakeLangfuse(live={"simone/a": (1, "x")})
    seen: list[PushResult] = []
    push({"simone/a": "x", "simone/b": "y"}, client, commit_message="m", on_result=seen.append)
    assert [r.name for r in seen] == ["simone/a", "simone/b"]
