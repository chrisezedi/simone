"""prompt_sync: local prompt files compared with, and pushed to, Langfuse production. No network."""

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import pytest
from langfuse.api import NotFoundError, Prompt_Chat, Prompt_Text
from langfuse.model import ChatPromptClient, TextPromptClient

from core.prompt_sync import (
    PromptStatus,
    PromptSyncError,
    PushResult,
    compare,
    list_agent_names,
    list_agent_prompts_differing_from_production,
    push,
    read_agent_prompt_files,
    read_prompt_files_of_every_agent,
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


def make_agent_folder(prompts_folder: Path, agent_name: str) -> Path:
    agent_folder = prompts_folder / agent_name
    agent_folder.mkdir()
    return agent_folder


def write(folder: Path, files: dict[str, str]) -> Path:
    for filename, text in files.items():
        (folder / filename).write_bytes(text.encode("utf-8"))
    return folder


# read_agent_prompt_files: one agent's prompt files


def test_simone_reads_each_md_file_directly_in_the_folder_as_a_simone_name(
    tmp_path: Path,
) -> None:
    folder = write(tmp_path, {"extract.md": "E\n", "cross_check.md": "X", "notes.txt": "no"})
    assert read_agent_prompt_files(folder, "simone") == {
        "simone/cross_check": "X",
        "simone/extract": "E\n",
    }


def test_prompt_files_keep_their_exact_bytes(tmp_path: Path) -> None:
    folder = write(tmp_path, {"reflect.md": "line one\r\nline two\n\n"})
    assert read_agent_prompt_files(folder, "simone") == {
        "simone/reflect": "line one\r\nline two\n\n"
    }


def test_an_empty_folder_has_no_prompt_files_for_simone(tmp_path: Path) -> None:
    with pytest.raises(PromptSyncError, match="no prompt files"):
        read_agent_prompt_files(tmp_path, "simone")


def test_simone_ignores_the_prompt_files_of_other_agents(tmp_path: Path) -> None:
    write(tmp_path, {"extract.md": "E"})
    write(make_agent_folder(tmp_path, "scriptwriter"), {"write_script.md": "W"})
    assert read_agent_prompt_files(tmp_path, "simone") == {"simone/extract": "E"}


def test_an_agent_subfolder_gives_its_prompts_the_agent_name_as_prefix(tmp_path: Path) -> None:
    write(tmp_path, {"extract.md": "E"})
    write(make_agent_folder(tmp_path, "scriptwriter"), {"write_script.md": "W", "notes.txt": "no"})
    assert read_agent_prompt_files(tmp_path, "scriptwriter") == {"scriptwriter/write_script": "W"}


def test_a_missing_agent_folder_has_no_prompt_files(tmp_path: Path) -> None:
    write(tmp_path, {"extract.md": "E"})
    with pytest.raises(PromptSyncError, match="no prompt files for scriptwriter"):
        read_agent_prompt_files(tmp_path, "scriptwriter")


def test_an_empty_agent_folder_has_no_prompt_files(tmp_path: Path) -> None:
    write(tmp_path, {"extract.md": "E"})
    make_agent_folder(tmp_path, "scriptwriter")
    with pytest.raises(PromptSyncError, match="no prompt files for scriptwriter"):
        read_agent_prompt_files(tmp_path, "scriptwriter")


def test_the_repository_holds_simones_langfuse_prompts() -> None:
    # plan and extract stay for old code; angle first uses plan_angle and extract_for_question.
    assert set(read_agent_prompt_files(REPO_PROMPTS, "simone")) == {
        "simone/plan",
        "simone/plan_angle",
        "simone/choose_angle",
        "simone/target_queries",
        "simone/choose_main_answer",
        "simone/enriching_queries",
        "simone/extract_for_main_answer",
        "simone/extract",
        "simone/extract_for_question",
        "simone/cross_check",
        "simone/reflect",
        "simone/revise",
        "simone/revise_for_main_answer",
        "simone/judge-true",
    }


# The judge's wording: the judge is trusted only with the exact text it was tested on.

TESTED_JUDGE_PROMPT_SHA256 = "3ca124aa1e28d6269873d407a601480eefaf06c83c9a932b799c01b461a405b3"


def assert_is_the_tested_judge_wording(judge_prompt_bytes: bytes) -> None:
    assert hashlib.sha256(judge_prompt_bytes).hexdigest() == TESTED_JUDGE_PROMPT_SHA256, (
        "prompts/judge-true.md no longer holds the wording the judge was tested with. "
        "Test the judge again before changing this fingerprint."
    )


def test_the_judge_prompt_file_holds_the_tested_wording() -> None:
    assert_is_the_tested_judge_wording((REPO_PROMPTS / "judge-true.md").read_bytes())


def test_a_changed_judge_prompt_is_refused_with_a_message_to_test_the_judge_again() -> None:
    changed_wording = (REPO_PROMPTS / "judge-true.md").read_bytes() + b" "
    with pytest.raises(AssertionError, match="Test the judge again"):
        assert_is_the_tested_judge_wording(changed_wording)


# list_agent_names and read_prompt_files_of_every_agent: every agent's prompt files, for push


def test_the_agents_are_simone_then_each_subfolder_in_name_order(tmp_path: Path) -> None:
    write(tmp_path, {"extract.md": "E"})
    make_agent_folder(tmp_path, "scriptwriter")
    make_agent_folder(tmp_path, "editor")
    assert list_agent_names(tmp_path) == ["simone", "editor", "scriptwriter"]


def test_hidden_folders_are_not_agents(tmp_path: Path) -> None:
    write(tmp_path, {"extract.md": "E"})
    make_agent_folder(tmp_path, ".obsidian")
    assert list_agent_names(tmp_path) == ["simone"]


def test_every_agents_prompt_files_are_read_together(tmp_path: Path) -> None:
    write(tmp_path, {"extract.md": "E"})
    write(make_agent_folder(tmp_path, "scriptwriter"), {"write_script.md": "W"})
    assert read_prompt_files_of_every_agent(tmp_path) == {
        "simone/extract": "E",
        "scriptwriter/write_script": "W",
    }


def test_an_empty_prompts_folder_has_no_prompt_files_for_any_agent(tmp_path: Path) -> None:
    with pytest.raises(PromptSyncError, match="no prompt files"):
        read_prompt_files_of_every_agent(tmp_path)


# list_agent_prompts_differing_from_production: the check a run makes before it starts


def test_only_the_named_agents_prompts_are_checked_against_production(tmp_path: Path) -> None:
    write(tmp_path, {"extract.md": "E", "reflect.md": "R"})
    write(make_agent_folder(tmp_path, "scriptwriter"), {"write_script.md": "never pushed"})
    client = FakeLangfuse(live={"simone/extract": (1, "E"), "simone/reflect": (1, "older R")})

    differing_prompt_names = list_agent_prompts_differing_from_production(
        tmp_path, "simone", client
    )

    assert differing_prompt_names == ["simone/reflect"]
    assert [fetch[0] for fetch in client.fetches] == ["simone/extract", "simone/reflect"]


def test_an_unpushed_scriptwriter_prompt_differs_from_production(tmp_path: Path) -> None:
    write(tmp_path, {"extract.md": "E"})
    write(make_agent_folder(tmp_path, "scriptwriter"), {"write_script.md": "never pushed"})
    client = FakeLangfuse(live={"simone/extract": (1, "E")})

    assert list_agent_prompts_differing_from_production(tmp_path, "scriptwriter", client) == [
        "scriptwriter/write_script"
    ]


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
