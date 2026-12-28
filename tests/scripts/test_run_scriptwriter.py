"""The run_scriptwriter command: arguments, startup order, exit codes and what it prints.

Every service is a fake (see ``tests/scriptwriter/test_run_on_dataset.py``), so nothing here
touches the network or a paid model.
"""

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal, NoReturn

import pytest
from langfuse.api import DatasetItem
from langfuse.model import ChatPromptClient, TextPromptClient

from core.config import ConfigError
from core.llm.errors import LLMCallError
from scripts.run_scriptwriter import ScriptwriterConnections, main
from tests.scriptwriter.small_script_prompts import (
    SCRIPT_PROMPT_FILES,
    SCRIPT_PROMPTS_IN_PRODUCTION,
)
from tests.scriptwriter.test_brief_to_model_input import airplane_mode_brief, weathernext_brief
from tests.scriptwriter.test_run_on_dataset import (
    AIRPLANE_MODE_TOPIC,
    STRESS_TEST_DATASET_NAME,
    WEATHERNEXT_TOPIC,
    FakeExperimentLangfuse,
    FakeLLMClient,
    langfuse_with_dataset,
    make_dataset_item,
    two_briefs,
)
from tests.test_prompt_sync import FakeLangfuse as FakePromptLangfuse
from tests.test_prompt_sync import make_agent_folder, write

NOW = datetime(2026, 11, 30, 14, 30, 59)


@dataclass
class FakeServices:
    """Everything the command connects to, with a count of how often traces were sent."""

    langfuse_client: FakeExperimentLangfuse = field(
        default_factory=lambda: langfuse_with_dataset(two_briefs())
    )
    llm_client: FakeLLMClient = field(default_factory=FakeLLMClient)
    prompt_fetcher: FakePromptLangfuse = field(
        default_factory=lambda: FakePromptLangfuse(live=SCRIPT_PROMPTS_IN_PRODUCTION)
    )
    send_count: int = 0
    use_local_prompts: bool = False

    def connect(self) -> ScriptwriterConnections:
        return ScriptwriterConnections(
            llm_client=self.llm_client,
            langfuse_client=self.langfuse_client,
            prompt_fetcher=self.prompt_fetcher,
            send_pending_traces_to_langfuse=self.count_send,
            use_local_prompts=self.use_local_prompts,
        )

    def count_send(self) -> None:
        self.send_count += 1


@pytest.fixture(autouse=True)
def prompts_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Every run reads its prompt files from a temporary folder, never the repository's."""
    write(make_agent_folder(tmp_path, "scriptwriter"), SCRIPT_PROMPT_FILES)
    monkeypatch.setattr("scripts.run_scriptwriter.PROMPTS_FOLDER", tmp_path)
    return tmp_path


def never_connected() -> ScriptwriterConnections:
    raise AssertionError("bad arguments must not connect to anything")


def run_command(arguments: list[str], services: FakeServices) -> int:
    return main(arguments, connect=services.connect, now=lambda: NOW)


# --- arguments ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "arguments",
    [
        ["extra"],
        ["--name"],
        ["--name", "  "],
        ["--limit"],
        ["--limit", "two"],
        ["--limit", "0"],
        ["--limit", "-3"],
        ["--dataset"],
        ["--dataset", "v1-dev"],
    ],
)
def test_bad_arguments_exit_1_without_connecting(arguments: list[str]) -> None:
    assert main(arguments, connect=never_connected, now=lambda: NOW) == 1


def test_help_exits_0() -> None:
    assert main(["--help"], connect=never_connected, now=lambda: NOW) == 0


def test_the_run_is_named_after_the_date_and_time_when_no_name_is_given() -> None:
    services = FakeServices()

    assert run_command([], services) == 0
    assert services.langfuse_client.experiment_calls[0].name == "2026-11-30 14:30"


def test_the_run_takes_the_name_given() -> None:
    services = FakeServices()

    assert run_command(["--name", "baseline"], services) == 0
    assert services.langfuse_client.experiment_calls[0].name == "baseline"


def test_a_limit_runs_only_the_first_briefs() -> None:
    services = FakeServices()

    assert run_command(["--limit", "1"], services) == 0
    assert services.langfuse_client.experiment_calls[0].dataset_item_ids == ["item-airplane-mode"]


def test_without_a_limit_every_brief_is_run() -> None:
    services = FakeServices()

    assert run_command([], services) == 0
    assert services.langfuse_client.experiment_calls[0].dataset_item_ids == [
        "item-airplane-mode",
        "item-weathernext",
    ]


def test_without_a_dataset_the_run_is_on_v2_dev() -> None:
    services = FakeServices()

    assert run_command([], services) == 0
    assert services.langfuse_client.datasets_asked_for == ["scriptwriter/v2/dev"]
    run_metadata = services.langfuse_client.experiment_calls[0].metadata
    assert run_metadata is not None
    assert run_metadata["dataset"] == "scriptwriter/v2/dev"


def test_dataset_stress_test_runs_on_the_stress_test_dataset() -> None:
    services = FakeServices(
        langfuse_client=langfuse_with_dataset(two_briefs(), STRESS_TEST_DATASET_NAME)
    )

    assert run_command(["--dataset", "stress-test", "--limit", "1"], services) == 0
    assert services.langfuse_client.datasets_asked_for == ["scriptwriter/stress-test"]
    run_metadata = services.langfuse_client.experiment_calls[0].metadata
    assert run_metadata is not None
    assert run_metadata["dataset"] == "scriptwriter/stress-test"
    assert run_metadata["briefs"] == "1 of 2"


def test_a_missing_stress_test_dataset_says_how_to_build_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    services = FakeServices(langfuse_client=FakeExperimentLangfuse())

    assert run_command(["--dataset", "stress-test"], services) == 2
    assert (
        "Couldn't start: dataset scriptwriter/stress-test not found in Langfuse. Create it with "
        "`uv run --env-file .env python -m scripts.create_scriptwriter_stress_dataset "
        "--run <simone run name> --apply`"
    ) in capsys.readouterr().out


# --- a finished run -----------------------------------------------------------------------------


def test_a_run_with_a_failed_brief_still_exits_0_and_prints_every_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    services = FakeServices(
        llm_client=FakeLLMClient(
            failures_by_topic={
                AIRPLANE_MODE_TOPIC: LLMCallError("write_script", "http", "down", 503)
            }
        )
    )

    assert run_command(["--name", "baseline"], services) == 0

    printed_lines = capsys.readouterr().out.splitlines()
    assert any(
        line.startswith("error")
        and AIRPLANE_MODE_TOPIC in line
        and "openrouter:write_script: http (503)" in line
        for line in printed_lines
    )
    assert any(line.startswith("ok") and WEATHERNEXT_TOPIC in line for line in printed_lines)
    assert "Langfuse experiment: https://lf/run" in printed_lines
    assert "Run name: baseline - 2026-11-30T14:30:00.000000Z" in printed_lines
    assert "1 ok, 1 failed" in printed_lines


def test_every_brief_reported_prints_no_reported_count(capsys: pytest.CaptureFixture[str]) -> None:
    assert run_command([], FakeServices()) == 0
    assert "briefs reported" not in capsys.readouterr().out


def test_fewer_reported_briefs_than_were_run_are_called_out(
    capsys: pytest.CaptureFixture[str],
) -> None:
    services = FakeServices()
    services.langfuse_client.dataset_item_ids_skipped_before_the_task = {"item-weathernext"}

    assert run_command([], services) == 0
    assert "1 of 2 briefs reported" in capsys.readouterr().out.splitlines()


def test_a_brief_given_as_a_json_string_is_written(capsys: pytest.CaptureFixture[str]) -> None:
    dataset_items: list[DatasetItem] = [
        make_dataset_item(json.dumps(airplane_mode_brief()), "item-as-text"),
        make_dataset_item(weathernext_brief(), "item-weathernext"),
    ]
    services = FakeServices(langfuse_client=langfuse_with_dataset(dataset_items))

    assert run_command([], services) == 0
    assert "2 ok, 0 failed" in capsys.readouterr().out.splitlines()


def test_the_prompt_is_fetched_once_for_the_whole_run_not_once_per_brief() -> None:
    services = FakeServices()

    assert run_command([], services) == 0

    # One read of each file for the check and one for the run, whatever the number of briefs.
    assert len(services.prompt_fetcher.fetches) == 2 * len(SCRIPT_PROMPT_FILES)
    assert services.llm_client.system_messages == ["You write scripts for reels. Say why."] * 2


def test_pending_traces_are_sent_to_langfuse_once_after_a_run() -> None:
    services = FakeServices()

    assert run_command([], services) == 0
    assert services.send_count == 1


# --- startup failures ---------------------------------------------------------------------------


def test_missing_settings_exit_2_with_a_plain_message(capsys: pytest.CaptureFixture[str]) -> None:
    def settings_missing() -> ScriptwriterConnections:
        raise ConfigError("missing required environment variable OPENROUTER_API_KEY")

    assert main([], connect=settings_missing, now=lambda: NOW) == 2
    assert (
        "Couldn't start: missing required environment variable OPENROUTER_API_KEY"
        in capsys.readouterr().out
    )


def test_a_stale_prompt_stops_the_run_before_any_model_call(
    capsys: pytest.CaptureFixture[str],
) -> None:
    services = FakeServices(
        prompt_fetcher=FakePromptLangfuse(
            live={**SCRIPT_PROMPTS_IN_PRODUCTION, "scriptwriter/why_story": (2, "older text")}
        )
    )

    assert run_command([], services) == 2

    printed = capsys.readouterr().out
    assert "Couldn't start: " in printed
    assert "scriptwriter/why_story" in printed
    assert "uv run python -m scripts.push_prompts" in printed
    assert "SIMONE_USE_LOCAL_PROMPTS=true" in printed
    assert services.prompt_fetcher.created == []
    assert services.langfuse_client.datasets_asked_for == []
    assert services.llm_client.system_messages == []
    assert services.send_count == 1


def test_a_prompt_missing_from_langfuse_stops_the_run_before_any_model_call() -> None:
    services = FakeServices(prompt_fetcher=FakePromptLangfuse())

    assert run_command([], services) == 2
    assert services.langfuse_client.datasets_asked_for == []
    assert services.llm_client.system_messages == []


def test_a_missing_prompt_file_stops_the_run_before_any_model_call(
    prompts_folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for file_name in SCRIPT_PROMPT_FILES:
        (prompts_folder / "scriptwriter" / file_name).unlink()
    services = FakeServices()

    assert run_command([], services) == 2
    assert "Couldn't start: no prompt files for scriptwriter" in capsys.readouterr().out
    assert services.llm_client.system_messages == []


def test_an_unpushed_simone_prompt_does_not_stop_a_scriptwriter_run(prompts_folder: Path) -> None:
    write(prompts_folder, {"extract.md": "an unpushed simone edit"})

    assert run_command([], FakeServices()) == 0


def test_a_missing_dataset_exits_2_and_still_sends_traces(
    capsys: pytest.CaptureFixture[str],
) -> None:
    services = FakeServices(langfuse_client=FakeExperimentLangfuse())

    assert run_command([], services) == 2
    assert (
        "Couldn't start: dataset scriptwriter/v2/dev not found in Langfuse"
        in capsys.readouterr().out
    )
    assert services.llm_client.system_messages == []
    assert services.send_count == 1


@dataclass
class PromptFetcherThatFailsAfterTheCheck(FakePromptLangfuse):
    """Answers the prompt-file check, then fails when the run fetches the prompt."""

    def get_prompt(
        self,
        name: str,
        *,
        version: int | None = None,
        label: str | None = None,
        type: Literal["text"] = "text",
        cache_ttl_seconds: int | None = None,
    ) -> TextPromptClient | ChatPromptClient:
        if len(self.fetches) == len(SCRIPT_PROMPT_FILES):
            raise ConnectionError("refused")
        return super().get_prompt(
            name, version=version, label=label, type=type, cache_ttl_seconds=cache_ttl_seconds
        )


def test_a_prompt_that_cannot_be_fetched_stops_the_run_before_the_dataset_is_read(
    capsys: pytest.CaptureFixture[str],
) -> None:
    services = FakeServices(
        prompt_fetcher=PromptFetcherThatFailsAfterTheCheck(live=SCRIPT_PROMPTS_IN_PRODUCTION)
    )

    assert run_command([], services) == 2
    assert (
        "Couldn't start: prompts: could not fetch scriptwriter/script_rules from Langfuse"
        in capsys.readouterr().out
    )
    assert services.langfuse_client.datasets_asked_for == []


def test_an_unexpected_error_while_connecting_exits_2_with_a_plain_message(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def connecting_fails() -> ScriptwriterConnections:
        raise RuntimeError("the Langfuse client could not be built")

    assert main([], connect=connecting_fails, now=lambda: NOW) == 2
    assert "Couldn't start: unexpected error (RuntimeError)" in capsys.readouterr().out


class LangfuseAuthError(Exception):
    """Stands in for an error the startup checks don't expect, e.g. Langfuse refusing the keys."""


def test_an_unexpected_error_during_the_startup_checks_exits_2_and_still_sends_traces(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fetch_fails_unexpectedly(prompt_fetcher: FakePromptLangfuse) -> NoReturn:
        raise LangfuseAuthError("401 unauthorized")

    monkeypatch.setattr(
        "scripts.run_scriptwriter.fetch_script_prompt_parts_for_run", fetch_fails_unexpectedly
    )
    services = FakeServices()

    assert run_command([], services) == 2
    assert "Couldn't start: unexpected error (LangfuseAuthError)" in capsys.readouterr().out
    assert services.llm_client.system_messages == []
    assert services.send_count == 1


def test_the_code_checks_are_summed_up_after_the_run(capsys: pytest.CaptureFixture[str]) -> None:
    services = FakeServices(
        llm_client=FakeLLMClient(
            failures_by_topic={
                AIRPLANE_MODE_TOPIC: LLMCallError("write_script", "http", "down", 503)
            }
        )
    )

    assert run_command(["--name", "baseline"], services) == 0

    printed_lines = capsys.readouterr().out.splitlines()
    assert "Checks (1 script written, 1 without a script):" in printed_lines
    check_lines = [line for line in printed_lines if line.startswith("  ") and " pass" in line]
    assert [line.split()[0] for line in check_lines] == [
        "fact_tags_exist_in_brief",
        "length_within_60_to_120_seconds",
        "voiceover_fits_frame_duration",
        "on_screen_text_is_short",
    ]


def test_with_local_prompts_the_edited_files_run_and_the_run_says_so(
    prompts_folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(prompts_folder, {"extract.md": "You extract facts."})  # the folder's usual layout
    (prompts_folder / "scriptwriter" / "script_rules.md").write_text(
        "Rules edited on a branch. [[STORYTELLING]]", encoding="utf-8"
    )
    services = FakeServices(use_local_prompts=True)

    exit_code = main(
        [], connect=services.connect, now=lambda: NOW, describe_git_commit=lambda: "abc1234"
    )

    assert exit_code == 0
    assert "Running on the local prompt files (commit abc1234)." in capsys.readouterr().out
    assert any("edited on a branch" in system for system in services.llm_client.system_messages)
    metadata = services.langfuse_client.experiment_calls[0].metadata
    assert metadata is not None
    assert (metadata["prompt_source"], metadata["git_commit"]) == ("local files", "abc1234")
    assert metadata["prompt_fingerprint"]
    assert services.prompt_fetcher.fetches == []
    assert services.prompt_fetcher.created == []
