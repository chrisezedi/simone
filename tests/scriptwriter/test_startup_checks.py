"""The checks that stop a scriptwriter run before any paid model call, against fakes.

Nothing here touches the network or a paid model.
"""

from pathlib import Path

import pytest

from scriptwriter.startup_checks import (
    ScriptwriterStartupError,
    check_scriptwriter_prompt_matches_production,
    fetch_dataset_items_to_run,
    fetch_write_script_prompt,
)
from simone.pipeline.prompt_store import FetchedPrompt
from tests.scriptwriter.test_run_on_dataset import (
    DATASET_NAME,
    STRESS_TEST_DATASET_NAME,
    FakeExperimentLangfuse,
    langfuse_with_dataset,
    two_briefs,
)
from tests.test_prompt_sync import FakeLangfuse as FakePromptLangfuse
from tests.test_prompt_sync import make_agent_folder, write


def scriptwriter_prompts_folder(tmp_path: Path, prompt_text: str) -> Path:
    write(make_agent_folder(tmp_path, "scriptwriter"), {"write_script.md": prompt_text})
    return tmp_path


def test_a_prompt_file_matching_production_passes_the_check(tmp_path: Path) -> None:
    prompts_folder = scriptwriter_prompts_folder(tmp_path, "the prompt")
    prompt_fetcher = FakePromptLangfuse(live={"scriptwriter/write_script": (4, "the prompt")})

    check_scriptwriter_prompt_matches_production(prompts_folder, prompt_fetcher)


def test_a_prompt_file_that_differs_from_production_stops_the_run(tmp_path: Path) -> None:
    prompts_folder = scriptwriter_prompts_folder(tmp_path, "an unpushed edit")
    prompt_fetcher = FakePromptLangfuse(live={"scriptwriter/write_script": (4, "the prompt")})

    with pytest.raises(ScriptwriterStartupError, match="scriptwriter/write_script") as stopped:
        check_scriptwriter_prompt_matches_production(prompts_folder, prompt_fetcher)

    assert "uv run python -m scripts.push_prompts" in str(stopped.value)


def test_a_prompt_missing_from_langfuse_stops_the_run(tmp_path: Path) -> None:
    prompts_folder = scriptwriter_prompts_folder(tmp_path, "the prompt")

    with pytest.raises(ScriptwriterStartupError, match="scriptwriter/write_script"):
        check_scriptwriter_prompt_matches_production(prompts_folder, FakePromptLangfuse())


def test_a_missing_prompt_file_stops_the_run_and_says_so(tmp_path: Path) -> None:
    with pytest.raises(ScriptwriterStartupError, match="no prompt files for scriptwriter"):
        check_scriptwriter_prompt_matches_production(tmp_path, FakePromptLangfuse())


def test_only_the_scriptwriter_prompts_are_checked(tmp_path: Path) -> None:
    prompts_folder = scriptwriter_prompts_folder(tmp_path, "the prompt")
    write(prompts_folder, {"extract.md": "an unpushed simone edit"})
    prompt_fetcher = FakePromptLangfuse(live={"scriptwriter/write_script": (4, "the prompt")})

    check_scriptwriter_prompt_matches_production(prompts_folder, prompt_fetcher)


def test_langfuse_failing_during_the_prompt_check_stops_the_run(tmp_path: Path) -> None:
    prompts_folder = scriptwriter_prompts_folder(tmp_path, "the prompt")
    prompt_fetcher = FakePromptLangfuse(get_error=ConnectionError("refused"))

    with pytest.raises(ScriptwriterStartupError, match=r"could not compare .*ConnectionError"):
        check_scriptwriter_prompt_matches_production(prompts_folder, prompt_fetcher)


def test_the_write_script_prompt_is_fetched_from_production() -> None:
    prompt_fetcher = FakePromptLangfuse(live={"scriptwriter/write_script": (4, "the prompt")})

    fetched_prompt = fetch_write_script_prompt(prompt_fetcher)

    assert fetched_prompt == FetchedPrompt("scriptwriter/write_script", 4, "the prompt")
    assert prompt_fetcher.fetches == [("scriptwriter/write_script", "production", "text", 0)]


def test_a_prompt_that_cannot_be_fetched_stops_the_run() -> None:
    prompt_fetcher = FakePromptLangfuse(get_error=ConnectionError("refused"))

    with pytest.raises(ScriptwriterStartupError, match="could not fetch scriptwriter/write_script"):
        fetch_write_script_prompt(prompt_fetcher)


def test_every_dataset_item_is_run_when_there_is_no_maximum() -> None:
    dataset_items_to_run = fetch_dataset_items_to_run(
        langfuse_with_dataset(two_briefs()), DATASET_NAME, None
    )

    assert dataset_items_to_run.dataset_brief_count == 2
    assert [dataset_item.id for dataset_item in dataset_items_to_run.items] == [
        "item-airplane-mode",
        "item-weathernext",
    ]


def test_a_maximum_runs_only_the_first_dataset_items() -> None:
    dataset_items_to_run = fetch_dataset_items_to_run(
        langfuse_with_dataset(two_briefs()), DATASET_NAME, 1
    )

    assert [dataset_item.id for dataset_item in dataset_items_to_run.items] == [
        "item-airplane-mode"
    ]
    # The run's details say it covered only part of the dataset.
    assert dataset_items_to_run.dataset_brief_count == 2


def test_a_maximum_above_the_dataset_size_runs_every_dataset_item() -> None:
    dataset_items_to_run = fetch_dataset_items_to_run(
        langfuse_with_dataset(two_briefs()), DATASET_NAME, 50
    )

    assert len(dataset_items_to_run.items) == 2


@pytest.mark.parametrize(
    ("langfuse_client", "expected_reason"),
    [
        (
            FakeExperimentLangfuse(),
            r"dataset scriptwriter/v2/dev not found in Langfuse\. Create it with "
            r"`uv run --env-file \.env python -m scripts\.create_scriptwriter_dataset_v2 --apply`",
        ),
        (langfuse_with_dataset([]), "dataset scriptwriter/v2/dev has no items"),
        (
            FakeExperimentLangfuse(dataset_error=ConnectionError("refused")),
            r"could not fetch dataset scriptwriter/v2/dev from Langfuse \(ConnectionError\)",
        ),
    ],
)
def test_a_missing_empty_or_unreachable_dataset_stops_the_run(
    langfuse_client: FakeExperimentLangfuse, expected_reason: str
) -> None:
    with pytest.raises(ScriptwriterStartupError, match=expected_reason):
        fetch_dataset_items_to_run(langfuse_client, DATASET_NAME, None)


def test_the_dataset_asked_for_is_the_one_chosen() -> None:
    langfuse_client = langfuse_with_dataset(two_briefs(), STRESS_TEST_DATASET_NAME)

    dataset_items_to_run = fetch_dataset_items_to_run(
        langfuse_client, STRESS_TEST_DATASET_NAME, None
    )

    assert langfuse_client.datasets_asked_for == [STRESS_TEST_DATASET_NAME]
    assert dataset_items_to_run.dataset_brief_count == 2


@pytest.mark.parametrize(
    ("langfuse_client", "expected_reason"),
    [
        (
            FakeExperimentLangfuse(),
            r"dataset scriptwriter/stress-test not found in Langfuse\. Create it with "
            r"`uv run --env-file \.env python -m scripts\.create_scriptwriter_stress_dataset "
            r"--run <simone run name> --apply`",
        ),
        (
            langfuse_with_dataset([], STRESS_TEST_DATASET_NAME),
            "dataset scriptwriter/stress-test has no items",
        ),
        (
            FakeExperimentLangfuse(dataset_error=ConnectionError("refused")),
            r"could not fetch dataset scriptwriter/stress-test from Langfuse \(ConnectionError\)",
        ),
    ],
)
def test_a_missing_empty_or_unreachable_stress_test_dataset_names_it_and_its_builder(
    langfuse_client: FakeExperimentLangfuse, expected_reason: str
) -> None:
    with pytest.raises(ScriptwriterStartupError, match=expected_reason):
        fetch_dataset_items_to_run(langfuse_client, STRESS_TEST_DATASET_NAME, None)
