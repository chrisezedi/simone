"""Reading one scriptwriter run back from Langfuse for the review page, against a fake client.

The three experiment item fixtures are real copies of what ``experiments.list_items`` returned
for the scriptwriter runs on 2026-11-30. Only three things were changed: the SDK's telemetry
keys were dropped from the metadata, the empty ``expectedOutput`` was dropped, and the API's
camelCase keys were renamed to the SDK's field names, so ``ExperimentItem.model_validate``
reads them. The three:
- ``experiment_item_weathernext_ok.json``: an ok script, with every metadata key;
- ``experiment_item_live_brief_ok.json``: an ok script for a live brief (El Niño), which has no
  ``facts_removed_by_judges`` or ``facts_graded_false_by_owner`` keys;
- ``experiment_item_credits_failed.json``: a failed script (no credits), which has no cost.
Their input and output are JSON strings and their metadata values are strings, as Langfuse
returns them. Nothing here touches the network.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import pytest
from langfuse.api import (
    DatasetItem,
    Experiment,
    ExperimentItem,
    ExperimentItemsResponse,
    ExperimentsResponse,
    NotFoundError,
)

from agents.scriptwriter.brief_to_model_input import UNREADABLE_TOPIC
from agents.scriptwriter.review_page_data import (
    ReviewedBrief,
    ScriptwriterRunNotFoundError,
    find_scriptwriter_run,
    read_reviewed_briefs,
)
from agents.scriptwriter.script_form import ScriptFrame
from agents.scriptwriter.storyboard_markdown import build_storyboard_markdown
from agents.scriptwriter.write_script import ScriptOutput
from tests.scriptwriter.test_script_form import (
    AIRPLANE_MODE_CLOSING_LINE,
    AIRPLANE_MODE_HARD_WORDS,
    AIRPLANE_MODE_HOOK_CHOICE_REASON,
    AIRPLANE_MODE_HOOK_OPTIONS,
    make_script_form,
)

FIXTURES_FOLDER = Path(__file__).parent / "fixtures"
SCRIPTWRITER_DATASET_ID = "scriptwriter-dataset-id"
RUN_DATASET_ID = "scriptwriter-v2-dataset-id"
RUN_DATASET_NAME = "scriptwriter/v2/dev"
HISTORY_DATASET_NAME = "scriptwriter/v1/dev"
STRESS_TEST_DATASET_ID = "scriptwriter-stress-test-dataset-id"
STRESS_TEST_DATASET_NAME = "scriptwriter/stress-test"
OTHER_DATASET_ID = "simone-dataset-id"
WEATHERNEXT_DATASET_ITEM_ID = "scriptwriter-v1-b_01M89HGYD4D9XBC1KHZ493YY6G"
EL_NINO_DATASET_ITEM_ID = "scriptwriter-v1-b_01M8M8DCZ08ZSGDS9MSGE4MQQ1"
MARATHON_DATASET_ITEM_ID = "scriptwriter-v1-b_01M89HMPSND5SHA4T3BFJNBY6W"
RUN_METADATA = {
    "model": "openai/gpt-6.2-sol",
    "provider": "openai",
    "reasoning_effort": "medium",
    "prompt": "scriptwriter/write_script v1",
    "dataset": "scriptwriter/v1/dev",
}


# --- building experiments and experiment items --------------------------------------------------


def make_experiment(
    name: str,
    started_at: str,
    *,
    dataset_id: str = SCRIPTWRITER_DATASET_ID,
    metadata: dict[str, str] | None = None,
) -> Experiment:
    return Experiment.model_validate(
        {
            "id": f"experiment {name} {dataset_id}",
            "name": name,
            "start_time": started_at,
            "end_time": started_at,
            "item_count": 15,
            "dataset_id": dataset_id,
            "metadata": metadata,
        }
    )


def load_experiment_item(file_name: str) -> ExperimentItem:
    return ExperimentItem.model_validate_json((FIXTURES_FOLDER / file_name).read_text())


def weathernext_experiment_item() -> ExperimentItem:
    return load_experiment_item("experiment_item_weathernext_ok.json")


def el_nino_experiment_item() -> ExperimentItem:
    return load_experiment_item("experiment_item_live_brief_ok.json")


def marathon_failed_experiment_item() -> ExperimentItem:
    return load_experiment_item("experiment_item_credits_failed.json")


def version_3_script_output_json() -> str:
    """A version-3 output, saved the way ``run_on_dataset`` saves it: with hook options, the
    reason for the chosen hook, an answer, a closing line, hard words and a narration."""
    frame = ScriptFrame(
        title="Hook",
        duration_seconds=3,
        scene="A phone on a tray table.",
        voiceover="Airplane mode doesn't always turn off Bluetooth.",
        on_screen_text="Bluetooth stays on?",
        facts=["C9"],
    )
    script = make_script_form(
        message="Airplane mode turns off fewer radios than you think.",
        arc="Hook → Payoff",
        frames=[frame],
        narration="Airplane mode doesn't always turn off Bluetooth.\nHere's why.",
    )
    script_output = ScriptOutput(
        script=script, storyboard_markdown=build_storyboard_markdown(script)
    )
    return json.dumps(script_output.model_dump(mode="json"))


def version_2_script_output_json() -> str:
    """A version-2 output: like version 3, but without the three fields version 3 added."""
    saved_output = json.loads(version_3_script_output_json())
    for field_added_in_version_3 in ("hook_choice_reason", "closing_line", "hard_words"):
        del saved_output["script"][field_added_in_version_3]
    return json.dumps(saved_output)


def weathernext_experiment_item_with_version_3_output() -> ExperimentItem:
    return change_experiment_item(
        weathernext_experiment_item(), {"output": version_3_script_output_json()}
    )


def weathernext_experiment_item_with_version_2_output() -> ExperimentItem:
    return change_experiment_item(
        weathernext_experiment_item(), {"output": version_2_script_output_json()}
    )


def change_experiment_item(
    experiment_item: ExperimentItem, changes: dict[str, object]
) -> ExperimentItem:
    """A copy of the experiment item with some of its fields replaced."""
    return experiment_item.model_copy(update=changes)


def change_metadata(experiment_item: ExperimentItem, changes: dict[str, object]) -> ExperimentItem:
    metadata: dict[str, object] = dict(experiment_item.metadata or {})
    metadata.update(changes)
    return change_experiment_item(experiment_item, {"metadata": metadata})


# --- the fake Langfuse client -------------------------------------------------------------------


def cursor_for_page(page_index: int) -> str:
    return f"page-{page_index}"


def page_index_from_cursor(cursor: str | None) -> int:
    if cursor is None:
        return 0
    return int(cursor.removeprefix("page-"))


def cut_page[Listed](
    everything: list[Listed], cursor: str | None, page_size: int
) -> tuple[list[Listed], str | None]:
    """One page of ``everything``, and the cursor of the next page (None on the last page)."""
    page_index = page_index_from_cursor(cursor)
    start = page_index * page_size
    page = everything[start : start + page_size]
    if start + page_size >= len(everything):
        return page, None
    return page, cursor_for_page(page_index + 1)


@dataclass
class FakeDataset:
    id: str
    items: Sequence[DatasetItem]


@dataclass
class FakeExperimentsApi:
    """Serves experiments and experiment items in pages, filtered the way the real API filters."""

    experiments: list[Experiment]
    experiment_items: list[ExperimentItem]
    page_size: int = 2
    experiment_list_requests: list[dict[str, object]] = field(default_factory=list)
    experiment_item_list_requests: list[dict[str, object]] = field(default_factory=list)

    def list(
        self,
        *,
        from_start_time: datetime,
        fields: str | None,
        limit: int | None,
        cursor: str | None,
        dataset_id: str | None,
    ) -> ExperimentsResponse:
        self.experiment_list_requests.append({"dataset_id": dataset_id, "fields": fields})
        matching_experiments: list[Experiment] = []
        for experiment in self.experiments:
            if dataset_id is None or experiment.dataset_id == dataset_id:
                matching_experiments.append(experiment)
        page, next_cursor = cut_page(matching_experiments, cursor, self.page_size)
        return ExperimentsResponse.model_validate({"data": page, "meta": {"cursor": next_cursor}})

    def list_items(
        self,
        *,
        from_start_time: datetime,
        fields: str | None,
        limit: int | None,
        cursor: str | None,
        experiment_id: str | None,
    ) -> ExperimentItemsResponse:
        self.experiment_item_list_requests.append(
            {"experiment_id": experiment_id, "fields": fields}
        )
        matching_experiment_items: list[ExperimentItem] = []
        for experiment_item in self.experiment_items:
            if experiment_item.experiment_id == experiment_id:
                matching_experiment_items.append(experiment_item)
        page, next_cursor = cut_page(matching_experiment_items, cursor, self.page_size)
        return ExperimentItemsResponse.model_validate(
            {"data": page, "meta": {"cursor": next_cursor}}
        )


@dataclass
class FakeLangfuseApi:
    experiments: FakeExperimentsApi


@dataclass
class FakeLangfuseClient:
    """Hands out datasets by name; a missing one raises ``NotFoundError``, as Langfuse does."""

    api: FakeLangfuseApi
    datasets_by_name: dict[str, FakeDataset]
    requested_dataset_names: list[str] = field(default_factory=list)

    def get_dataset(self, name: str) -> FakeDataset:
        self.requested_dataset_names.append(name)
        if name not in self.datasets_by_name:
            raise NotFoundError(body="not found")
        return self.datasets_by_name[name]


def make_dataset_item(dataset_item_id: str) -> DatasetItem:
    return DatasetItem.model_validate(
        {
            "id": dataset_item_id,
            "status": "ACTIVE",
            "input": None,
            "expected_output": None,
            "metadata": None,
            "dataset_id": SCRIPTWRITER_DATASET_ID,
            "dataset_name": "scriptwriter/v1/dev",
            "created_at": "2026-11-30T12:00:00Z",
            "updated_at": "2026-11-30T12:00:00Z",
            "media_references": [],
        }
    )


def make_langfuse_client(
    *,
    experiments: list[Experiment] | None = None,
    experiment_items: list[ExperimentItem] | None = None,
    dataset_item_ids: list[str] | None = None,
) -> FakeLangfuseClient:
    if dataset_item_ids is None:
        dataset_item_ids = [
            MARATHON_DATASET_ITEM_ID,
            WEATHERNEXT_DATASET_ITEM_ID,
            EL_NINO_DATASET_ITEM_ID,
        ]
    dataset_items: list[DatasetItem] = []
    for dataset_item_id in dataset_item_ids:
        dataset_items.append(make_dataset_item(dataset_item_id))
    experiments_api = FakeExperimentsApi(
        experiments=experiments or [], experiment_items=experiment_items or []
    )
    # By default only v1 exists, as before scriptwriter/v2/dev is created.
    return FakeLangfuseClient(
        api=FakeLangfuseApi(experiments=experiments_api),
        datasets_by_name={
            HISTORY_DATASET_NAME: FakeDataset(id=SCRIPTWRITER_DATASET_ID, items=dataset_items)
        },
    )


# --- finding the run ----------------------------------------------------------------------------


def test_a_full_run_name_finds_that_exact_run() -> None:
    langfuse_client = make_langfuse_client(
        experiments=[
            make_experiment("baseline - 2026-11-30T14:49:37.944868Z", "2026-11-30T14:49:38Z"),
            make_experiment("baseline - 2026-11-30T14:10:06.060550Z", "2026-11-30T14:10:06Z"),
        ]
    )

    run = find_scriptwriter_run(langfuse_client, "baseline - 2026-11-30T14:10:06.060550Z")

    assert run.details.run_name == "baseline - 2026-11-30T14:10:06.060550Z"
    assert run.details.started_at == datetime(2026, 11, 30, 14, 10, 6, tzinfo=UTC)


def test_a_label_used_twice_finds_the_newest_run_even_when_it_is_listed_last() -> None:
    langfuse_client = make_langfuse_client(
        experiments=[
            make_experiment("baseline - 2026-11-30T14:10:06.060550Z", "2026-11-30T14:10:06Z"),
            make_experiment("trial-1 - 2026-11-30T14:08:49.548384Z", "2026-11-30T14:08:49Z"),
            make_experiment("baseline - 2026-11-30T14:49:37.944868Z", "2026-11-30T14:49:38Z"),
        ]
    )

    run = find_scriptwriter_run(langfuse_client, "baseline")

    assert run.details.run_name == "baseline - 2026-11-30T14:49:37.944868Z"


def test_a_label_does_not_match_a_run_whose_name_only_contains_it() -> None:
    langfuse_client = make_langfuse_client(
        experiments=[
            make_experiment("baseline - 2026-11-30T14:10:06.060550Z", "2026-11-30T14:10:06Z"),
            make_experiment(
                "scriptwriter-baseline - 2026-11-30T14:51:10.153636Z", "2026-11-30T14:51:10Z"
            ),
        ]
    )

    run = find_scriptwriter_run(langfuse_client, "baseline")

    assert run.details.run_name == "baseline - 2026-11-30T14:10:06.060550Z"


def test_a_label_does_not_match_a_newer_run_whose_label_only_starts_with_it() -> None:
    langfuse_client = make_langfuse_client(
        experiments=[
            make_experiment("baseline - 2026-11-30T14:10:06.060550Z", "2026-11-30T14:10:06Z"),
            make_experiment("baseline - v2 - 2026-11-30T15:00:00.000000Z", "2026-11-30T15:00:00Z"),
        ]
    )

    run = find_scriptwriter_run(langfuse_client, "baseline")

    assert run.details.run_name == "baseline - 2026-11-30T14:10:06.060550Z"


def test_a_newer_run_with_the_same_label_on_another_dataset_is_ignored() -> None:
    langfuse_client = make_langfuse_client(
        experiments=[
            make_experiment("baseline - 2026-11-30T14:10:06.060550Z", "2026-11-30T14:10:06Z"),
            make_experiment(
                "baseline - 2026-11-30T18:00:00.000000Z",
                "2026-11-30T18:00:00Z",
                dataset_id=OTHER_DATASET_ID,
            ),
        ]
    )

    run = find_scriptwriter_run(langfuse_client, "baseline")

    assert run.details.run_name == "baseline - 2026-11-30T14:10:06.060550Z"
    assert langfuse_client.requested_dataset_names == [
        RUN_DATASET_NAME,
        STRESS_TEST_DATASET_NAME,
        HISTORY_DATASET_NAME,
    ]
    for request in langfuse_client.api.experiments.experiment_list_requests:
        assert request["dataset_id"] == SCRIPTWRITER_DATASET_ID


def test_a_run_on_a_later_page_of_experiments_is_found() -> None:
    langfuse_client = make_langfuse_client(
        experiments=[
            make_experiment("trial-1 - 2026-11-30T14:08:49.548384Z", "2026-11-30T14:08:49Z"),
            make_experiment("trial-2 - 2026-11-30T14:09:49.548384Z", "2026-11-30T14:09:49Z"),
            make_experiment("trial-3 - 2026-11-30T14:10:49.548384Z", "2026-11-30T14:10:49Z"),
            make_experiment("late - 2026-11-30T14:11:49.548384Z", "2026-11-30T14:11:49Z"),
            make_experiment("late - 2026-11-30T14:12:49.548384Z", "2026-11-30T14:12:49Z"),
        ]
    )

    run = find_scriptwriter_run(langfuse_client, "late")

    assert run.details.run_name == "late - 2026-11-30T14:12:49.548384Z"
    assert len(langfuse_client.api.experiments.experiment_list_requests) == 3


# --- finding the run in the run dataset (v2) and the history datasets (v1) -----------------------


def add_run_dataset(
    langfuse_client: FakeLangfuseClient, dataset_item_ids: list[str]
) -> FakeLangfuseClient:
    """Give the fake client scriptwriter/v2/dev too, holding these items in this order."""
    dataset_items = [make_dataset_item(dataset_item_id) for dataset_item_id in dataset_item_ids]
    langfuse_client.datasets_by_name[RUN_DATASET_NAME] = FakeDataset(
        id=RUN_DATASET_ID, items=dataset_items
    )
    return langfuse_client


def test_a_run_on_the_v2_dataset_is_found_with_v2s_brief_order() -> None:
    langfuse_client = add_run_dataset(
        make_langfuse_client(
            experiments=[
                make_experiment(
                    "v4 - 2026-12-02T10:00:00.000000Z",
                    "2026-12-02T10:00:00Z",
                    dataset_id=RUN_DATASET_ID,
                )
            ]
        ),
        ["scriptwriter-v2-a", "scriptwriter-v2-b"],
    )

    run = find_scriptwriter_run(langfuse_client, "v4")

    assert run.details.run_name == "v4 - 2026-12-02T10:00:00.000000Z"
    assert run.dataset_item_ids_in_order == ("scriptwriter-v2-a", "scriptwriter-v2-b")


def test_an_older_run_on_v1_is_still_found_with_v1s_brief_order() -> None:
    langfuse_client = add_run_dataset(
        make_langfuse_client(
            experiments=[
                make_experiment(
                    "scriptwriter-v3 - 2026-12-01T14:48:05.129595Z", "2026-12-01T14:48:05Z"
                )
            ],
            dataset_item_ids=[EL_NINO_DATASET_ITEM_ID, WEATHERNEXT_DATASET_ITEM_ID],
        ),
        ["scriptwriter-v2-a"],
    )

    run = find_scriptwriter_run(langfuse_client, "scriptwriter-v3")

    assert run.dataset_item_ids_in_order == (EL_NINO_DATASET_ITEM_ID, WEATHERNEXT_DATASET_ITEM_ID)


def test_a_label_on_both_datasets_finds_the_newest_run_across_both() -> None:
    langfuse_client = add_run_dataset(
        make_langfuse_client(
            experiments=[
                make_experiment("rerun - 2026-12-01T09:00:00.000000Z", "2026-12-01T09:00:00Z"),
                make_experiment(
                    "rerun - 2026-12-02T09:00:00.000000Z",
                    "2026-12-02T09:00:00Z",
                    dataset_id=RUN_DATASET_ID,
                ),
            ]
        ),
        ["scriptwriter-v2-a"],
    )

    run = find_scriptwriter_run(langfuse_client, "rerun")

    assert run.details.run_name == "rerun - 2026-12-02T09:00:00.000000Z"
    assert run.dataset_item_ids_in_order == ("scriptwriter-v2-a",)


def add_stress_test_dataset(
    datasets_by_name: dict[str, FakeDataset],
    dataset_item_ids: tuple[str, ...] = (WEATHERNEXT_DATASET_ITEM_ID, EL_NINO_DATASET_ITEM_ID),
) -> None:
    """Add scriptwriter/stress-test, holding these items in this order."""
    dataset_items = [make_dataset_item(dataset_item_id) for dataset_item_id in dataset_item_ids]
    datasets_by_name[STRESS_TEST_DATASET_NAME] = FakeDataset(
        id=STRESS_TEST_DATASET_ID, items=dataset_items
    )


def test_a_run_on_the_stress_test_dataset_is_found_with_its_brief_order() -> None:
    langfuse_client = make_langfuse_client(
        experiments=[
            make_experiment(
                "stress - 2026-12-02T11:00:00.000000Z",
                "2026-12-02T11:00:00Z",
                dataset_id=STRESS_TEST_DATASET_ID,
            )
        ]
    )
    add_stress_test_dataset(
        langfuse_client.datasets_by_name, ("scriptwriter-stress-b", "scriptwriter-stress-a")
    )

    run = find_scriptwriter_run(langfuse_client, "stress")

    assert run.details.run_name == "stress - 2026-12-02T11:00:00.000000Z"
    assert run.dataset_item_ids_in_order == ("scriptwriter-stress-b", "scriptwriter-stress-a")


def test_no_dataset_at_all_raises_run_not_found() -> None:
    langfuse_client = make_langfuse_client()
    langfuse_client.datasets_by_name.clear()

    with pytest.raises(ScriptwriterRunNotFoundError, match="baseline"):
        find_scriptwriter_run(langfuse_client, "baseline")


def test_no_run_with_the_label_raises_an_error_that_names_the_label() -> None:
    langfuse_client = make_langfuse_client(
        experiments=[
            make_experiment("baseline - 2026-11-30T14:10:06.060550Z", "2026-11-30T14:10:06Z"),
        ]
    )

    with pytest.raises(ScriptwriterRunNotFoundError, match="no-such-run"):
        find_scriptwriter_run(langfuse_client, "no-such-run")


def test_the_run_details_come_from_the_run_metadata() -> None:
    langfuse_client = make_langfuse_client(
        experiments=[
            make_experiment(
                "scriptwriter-baseline - 2026-11-30T14:51:10.153636Z",
                "2026-11-30T14:51:10Z",
                metadata=RUN_METADATA,
            ),
        ]
    )

    run = find_scriptwriter_run(langfuse_client, "scriptwriter-baseline")

    assert run.details.model == "openai/gpt-6.2-sol"
    assert run.details.provider == "openai"
    assert run.details.reasoning_effort == "medium"
    assert run.details.prompt_name_and_version == "scriptwriter/write_script v1"


def test_run_details_missing_from_the_run_metadata_are_none() -> None:
    langfuse_client = make_langfuse_client(
        experiments=[
            make_experiment(
                "old - 2026-11-30T14:51:10.153636Z",
                "2026-11-30T14:51:10Z",
                metadata={"model": "openai/gpt-6.2-sol"},
            ),
            make_experiment("older - 2026-11-30T14:41:10.153636Z", "2026-11-30T14:41:10Z"),
        ]
    )

    run = find_scriptwriter_run(langfuse_client, "old")
    run_without_metadata = find_scriptwriter_run(langfuse_client, "older")

    assert run.details.model == "openai/gpt-6.2-sol"
    assert run.details.provider is None
    assert run.details.reasoning_effort is None
    assert run.details.prompt_name_and_version is None
    assert run_without_metadata.details.model is None


def test_the_run_remembers_the_dataset_items_in_dataset_order() -> None:
    langfuse_client = make_langfuse_client(
        experiments=[make_experiment("a run - 2026-11-30T14:51:10Z", "2026-11-30T14:51:10Z")],
        dataset_item_ids=[EL_NINO_DATASET_ITEM_ID, WEATHERNEXT_DATASET_ITEM_ID],
    )

    run = find_scriptwriter_run(langfuse_client, "a run")

    assert run.dataset_item_ids_in_order == (EL_NINO_DATASET_ITEM_ID, WEATHERNEXT_DATASET_ITEM_ID)


# --- reading the run's briefs -------------------------------------------------------------------


def read_briefs_of(
    experiment_items: list[ExperimentItem], dataset_item_ids: list[str] | None = None
) -> list[ReviewedBrief]:
    """Read the given experiment items back as one run's reviewed briefs."""
    langfuse_client = make_langfuse_client(
        experiments=[make_experiment("a run - 2026-11-30T14:51:10Z", "2026-11-30T14:51:10Z")],
        dataset_item_ids=dataset_item_ids,
    )
    run = find_scriptwriter_run(langfuse_client, "a run")
    for experiment_item in experiment_items:
        experiment_item_in_run = change_experiment_item(
            experiment_item, {"experiment_id": run.experiment_id}
        )
        langfuse_client.api.experiments.experiment_items.append(experiment_item_in_run)
    return read_reviewed_briefs(langfuse_client, run)


def read_one_brief(experiment_item: ExperimentItem) -> ReviewedBrief:
    [reviewed_brief] = read_briefs_of([experiment_item])
    return reviewed_brief


def test_an_ok_experiment_item_with_json_string_input_and_output_is_read_in_full() -> None:
    reviewed_brief = read_one_brief(weathernext_experiment_item())

    assert reviewed_brief.topic.startswith("What does Google's new WeatherNext 3")
    assert reviewed_brief.brief is not None
    assert reviewed_brief.brief.topic == reviewed_brief.topic
    assert reviewed_brief.script is not None
    assert reviewed_brief.script.message.startswith("Google\u2019s WeatherNext 3 release")
    assert reviewed_brief.storyboard_markdown is not None
    assert reviewed_brief.storyboard_markdown.startswith("---\nformat: 1080x1920\n")
    assert reviewed_brief.error_detail is None
    assert reviewed_brief.trace_id == "71932b510a466c6f5f50bba74eb1231e"
    assert reviewed_brief.cost_usd == pytest.approx(0.0241386)


def test_a_script_written_before_version_2_is_read_with_no_hook_options_answer_or_narration() -> (
    None
):
    reviewed_brief = read_one_brief(weathernext_experiment_item())

    assert reviewed_brief.script is not None
    assert reviewed_brief.script.hook_options is None
    assert reviewed_brief.script.chosen_hook is None
    assert reviewed_brief.script.answer is None
    assert reviewed_brief.script.narration is None
    assert reviewed_brief.script.hook_choice_reason is None
    assert reviewed_brief.script.closing_line is None
    assert reviewed_brief.script.hard_words is None
    assert len(reviewed_brief.script.frames) > 0


def test_a_version_2_script_is_read_with_its_hook_options_answer_and_narration() -> None:
    reviewed_brief = read_one_brief(weathernext_experiment_item_with_version_2_output())

    assert reviewed_brief.error_detail is None
    assert reviewed_brief.script is not None
    assert reviewed_brief.script.hook_options == AIRPLANE_MODE_HOOK_OPTIONS
    assert reviewed_brief.script.chosen_hook == AIRPLANE_MODE_HOOK_OPTIONS[0]
    assert reviewed_brief.script.answer is not None
    assert reviewed_brief.script.answer.startswith("Airplane mode turns off the cell radio")
    assert reviewed_brief.script.narration == (
        "Airplane mode doesn't always turn off Bluetooth.\nHere's why."
    )
    assert reviewed_brief.script.message == "Airplane mode turns off fewer radios than you think."
    # Version 2 had no hook choice reason, closing line or hard words.
    assert reviewed_brief.script.hook_choice_reason is None
    assert reviewed_brief.script.closing_line is None
    assert reviewed_brief.script.hard_words is None


def test_a_version_3_script_is_read_with_its_hook_reason_closing_line_and_hard_words() -> None:
    reviewed_brief = read_one_brief(weathernext_experiment_item_with_version_3_output())

    assert reviewed_brief.error_detail is None
    assert reviewed_brief.script is not None
    assert reviewed_brief.script.hook_choice_reason == AIRPLANE_MODE_HOOK_CHOICE_REASON
    assert reviewed_brief.script.closing_line == AIRPLANE_MODE_CLOSING_LINE
    assert reviewed_brief.script.hard_words == AIRPLANE_MODE_HARD_WORDS


def test_fact_id_lists_written_as_json_text_in_the_metadata_are_read_as_lists() -> None:
    reviewed_brief = read_one_brief(weathernext_experiment_item())

    assert reviewed_brief.fact_ids_unsure_by_judges == ["C43"]
    assert reviewed_brief.fact_ids_graded_false_by_owner == ["C9"]
    assert reviewed_brief.fact_ids_removed_by_judges == ["C9"]


def test_fact_id_lists_stored_as_real_lists_are_read_too() -> None:
    experiment_item = change_metadata(
        weathernext_experiment_item(),
        {"facts_unsure_by_judges": ["C1", "C2"], "facts_removed_by_judges": []},
    )

    reviewed_brief = read_one_brief(experiment_item)

    assert reviewed_brief.fact_ids_unsure_by_judges == ["C1", "C2"]
    assert reviewed_brief.fact_ids_removed_by_judges == []


def test_a_live_brief_without_the_removed_or_owner_false_keys_has_empty_lists() -> None:
    reviewed_brief = read_one_brief(el_nino_experiment_item())

    assert reviewed_brief.script is not None
    assert reviewed_brief.fact_ids_removed_by_judges == []
    assert reviewed_brief.fact_ids_graded_false_by_owner == []
    assert reviewed_brief.fact_ids_unsure_by_judges == []


def test_a_fact_id_list_that_is_not_a_list_of_ids_is_read_as_empty() -> None:
    experiment_item = change_metadata(
        weathernext_experiment_item(), {"facts_unsure_by_judges": "C1, C2"}
    )

    reviewed_brief = read_one_brief(experiment_item)

    assert reviewed_brief.fact_ids_unsure_by_judges == []


def test_a_failed_script_keeps_its_brief_and_its_failure_reason_and_has_no_known_cost() -> None:
    reviewed_brief = read_one_brief(marathon_failed_experiment_item())

    assert reviewed_brief.brief is not None
    assert reviewed_brief.topic == reviewed_brief.brief.topic
    assert reviewed_brief.script is None
    assert reviewed_brief.storyboard_markdown is None
    assert reviewed_brief.error_detail == "openrouter:write_script: credits (402)"
    assert reviewed_brief.cost_usd is None
    assert reviewed_brief.trace_id == "c4dd2243a6f3e8ebf10e95d80c2d509b"


def test_input_and_output_stored_as_json_data_are_read_like_json_strings() -> None:
    experiment_item = weathernext_experiment_item()
    assert isinstance(experiment_item.input, str)
    assert isinstance(experiment_item.output, str)
    experiment_item_as_data = change_experiment_item(
        experiment_item,
        {"input": json.loads(experiment_item.input), "output": json.loads(experiment_item.output)},
    )

    from_strings = read_one_brief(experiment_item)
    from_data = read_one_brief(experiment_item_as_data)

    assert from_data == from_strings


def test_an_unreadable_input_becomes_a_reviewed_brief_that_says_why() -> None:
    experiment_item = change_experiment_item(
        weathernext_experiment_item(), {"input": "{this is not json"}
    )

    reviewed_brief = read_one_brief(experiment_item)

    assert reviewed_brief.topic == UNREADABLE_TOPIC
    assert reviewed_brief.brief is None
    assert reviewed_brief.error_detail is not None
    assert "not a valid brief" in reviewed_brief.error_detail


def test_an_input_that_is_json_but_not_a_brief_keeps_its_topic_and_says_why() -> None:
    experiment_item = change_experiment_item(
        weathernext_experiment_item(), {"input": {"topic": "Half a brief"}}
    )

    reviewed_brief = read_one_brief(experiment_item)

    assert reviewed_brief.topic == "Half a brief"
    assert reviewed_brief.brief is None
    assert reviewed_brief.error_detail is not None
    assert "not a valid brief" in reviewed_brief.error_detail


def test_an_unreadable_output_becomes_a_failed_brief_that_says_why() -> None:
    experiment_item = change_experiment_item(
        weathernext_experiment_item(), {"output": '{"status": "ok", "script": {}}'}
    )

    reviewed_brief = read_one_brief(experiment_item)

    assert reviewed_brief.brief is not None
    assert reviewed_brief.script is None
    assert reviewed_brief.storyboard_markdown is None
    assert reviewed_brief.error_detail is not None
    assert reviewed_brief.error_detail.startswith("the script output can't be read")


def test_a_missing_output_becomes_a_failed_brief_that_says_so() -> None:
    experiment_item = change_experiment_item(weathernext_experiment_item(), {"output": None})

    reviewed_brief = read_one_brief(experiment_item)

    assert reviewed_brief.script is None
    assert reviewed_brief.error_detail == "no script output was saved"


def test_an_experiment_item_with_neither_input_nor_output_readable_names_both_problems() -> None:
    experiment_item = change_experiment_item(
        weathernext_experiment_item(), {"input": None, "output": "not json"}
    )

    reviewed_brief = read_one_brief(experiment_item)

    assert reviewed_brief.error_detail is not None
    assert "not a valid brief" in reviewed_brief.error_detail
    assert "the script output can't be read" in reviewed_brief.error_detail


def test_a_cost_that_is_not_a_number_is_unknown() -> None:
    for unreadable_cost in ["not a number", "nan", None, True]:
        experiment_item = change_metadata(
            weathernext_experiment_item(), {"cost_usd": unreadable_cost}
        )

        assert read_one_brief(experiment_item).cost_usd is None


def test_a_cost_stored_as_a_number_is_read_as_is() -> None:
    experiment_item = change_metadata(weathernext_experiment_item(), {"cost_usd": 0.5})

    assert read_one_brief(experiment_item).cost_usd == 0.5


def test_the_briefs_come_back_in_dataset_order_across_several_pages() -> None:
    # Langfuse lists experiment items newest first; the dataset order here is El Niño,
    # WeatherNext, then the marathon.
    reviewed_briefs = read_briefs_of(
        [
            marathon_failed_experiment_item(),
            weathernext_experiment_item(),
            el_nino_experiment_item(),
        ],
        dataset_item_ids=[
            EL_NINO_DATASET_ITEM_ID,
            WEATHERNEXT_DATASET_ITEM_ID,
            MARATHON_DATASET_ITEM_ID,
        ],
    )

    trace_ids: list[str | None] = []
    for reviewed_brief in reviewed_briefs:
        trace_ids.append(reviewed_brief.trace_id)
    assert trace_ids == [
        "3120722f9a72cd346953b3b278b5d7f9",
        "71932b510a466c6f5f50bba74eb1231e",
        "c4dd2243a6f3e8ebf10e95d80c2d509b",
    ]


def test_an_experiment_item_whose_dataset_item_left_the_dataset_comes_last_and_is_kept() -> None:
    reviewed_briefs = read_briefs_of(
        [weathernext_experiment_item(), el_nino_experiment_item()],
        dataset_item_ids=[EL_NINO_DATASET_ITEM_ID],
    )

    assert len(reviewed_briefs) == 2
    assert reviewed_briefs[0].trace_id == "3120722f9a72cd346953b3b278b5d7f9"
    assert reviewed_briefs[1].trace_id == "71932b510a466c6f5f50bba74eb1231e"


def test_experiment_items_are_read_with_their_input_output_and_metadata() -> None:
    langfuse_client = make_langfuse_client(
        experiments=[make_experiment("a run - 2026-11-30T14:51:10Z", "2026-11-30T14:51:10Z")],
    )
    run = find_scriptwriter_run(langfuse_client, "a run")

    read_reviewed_briefs(langfuse_client, run)

    assert langfuse_client.api.experiments.experiment_item_list_requests == [
        {"experiment_id": run.experiment_id, "fields": "core,io,metadata"}
    ]


def test_a_v2_brief_reads_the_facts_removed_by_the_owner() -> None:
    # In scriptwriter/v2/dev the owner's false facts are removed from the brief, so the item has
    # facts_removed_by_owner instead of facts_graded_false_by_owner.
    v1_metadata = dict(weathernext_experiment_item().metadata or {})
    del v1_metadata["facts_graded_false_by_owner"]
    v2_metadata = {**v1_metadata, "facts_removed_by_owner": '["C16","C18"]'}
    experiment_item = change_experiment_item(
        weathernext_experiment_item(), {"metadata": v2_metadata}
    )

    reviewed_brief = read_one_brief(experiment_item)

    assert reviewed_brief.fact_ids_removed_by_owner == ["C16", "C18"]
    assert reviewed_brief.fact_ids_graded_false_by_owner == []


def test_a_v1_brief_has_no_facts_removed_by_the_owner() -> None:
    assert read_one_brief(weathernext_experiment_item()).fact_ids_removed_by_owner == []
