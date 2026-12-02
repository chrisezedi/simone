"""The create_scriptwriter_grading_queue command, against a fake Langfuse.

The run, its dataset and its three experiment items come from the review page's data tests
(``tests/scriptwriter/test_review_page_data.py``): the dataset lists the marathon brief (whose
script failed), then WeatherNext, then El Niño. Annotation queues, queue items and score
configs are served in pages of two, so every listing must follow the pages. Nothing here
touches the network.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import NoReturn

import pytest
from langfuse.api import (
    AnnotationQueue,
    AnnotationQueueItem,
    AnnotationQueueObjectType,
    Experiment,
    ExperimentItem,
    NotFoundError,
    PaginatedAnnotationQueueItems,
    PaginatedAnnotationQueues,
    ScoreConfig,
    ScoreConfigs,
)

from scripts.create_scriptwriter_grading_queue import TRACE_OBJECT_TYPE, main
from simone.config import ConfigError
from tests.scripts.test_save_scriptwriter_grades import FakeScoresApi, make_stored_score
from tests.scriptwriter.test_review_page_data import (
    FakeDataset,
    FakeExperimentsApi,
    change_experiment_item,
    el_nino_experiment_item,
    make_experiment,
    make_langfuse_client,
    marathon_failed_experiment_item,
    weathernext_experiment_item,
)

RUN_LABEL = "scriptwriter-v3-on-stress-test-round-1"
RUN_NAME = f"{RUN_LABEL} - 2026-12-02T10:00:00.000000Z"
QUEUE_NAME = f"{RUN_LABEL}-grading"
WEATHERNEXT_TRACE_ID = "71932b510a466c6f5f50bba74eb1231e"
EL_NINO_TRACE_ID = "3120722f9a72cd346953b3b278b5d7f9"
MARATHON_TRACE_ID = "c4dd2243a6f3e8ebf10e95d80c2d509b"
EASY_TO_UNDERSTAND_CONFIG_ID = "config-easy"
GROUNDING_CONFIG_ID = "config-grounding"
EASY_TO_UNDERSTAND = "human-easy-to-understand"
GROUNDING = "human-script-grounding"
SECRET_IN_ERROR = "secret response body"
FAKE_PAGE_SIZE = 2
TIMESTAMP = "2026-12-02T10:00:00Z"


# --- building Langfuse's objects ----------------------------------------------------------------


def make_score_config(config_id: str, name: str, *, is_archived: bool = False) -> ScoreConfig:
    return ScoreConfig.model_validate(
        {
            "id": config_id,
            "name": name,
            "created_at": TIMESTAMP,
            "updated_at": TIMESTAMP,
            "project_id": "project-1",
            "data_type": "CATEGORICAL",
            "is_archived": is_archived,
        }
    )


def make_queue(queue_id: str, name: str, score_config_ids: list[str]) -> AnnotationQueue:
    return AnnotationQueue.model_validate(
        {
            "id": queue_id,
            "name": name,
            "score_config_ids": score_config_ids,
            "created_at": TIMESTAMP,
            "updated_at": TIMESTAMP,
        }
    )


def make_queue_item(queue_id: str, trace_id: str) -> AnnotationQueueItem:
    return AnnotationQueueItem.model_validate(
        {
            "id": f"item-{trace_id}",
            "queue_id": queue_id,
            "object_id": trace_id,
            "object_type": "TRACE",
            "status": "PENDING",
            "created_at": TIMESTAMP,
            "updated_at": TIMESTAMP,
        }
    )


def page_meta(page: int, total_items: int) -> dict[str, int]:
    total_pages = (total_items + FAKE_PAGE_SIZE - 1) // FAKE_PAGE_SIZE
    return {
        "page": page,
        "limit": FAKE_PAGE_SIZE,
        "total_items": total_items,
        "total_pages": total_pages,
    }


def cut_numbered_page[Listed](everything: list[Listed], page: int | None) -> list[Listed]:
    """Page ``page`` (from 1, as Langfuse counts) of ``everything``."""
    start = ((page or 1) - 1) * FAKE_PAGE_SIZE
    return everything[start : start + FAKE_PAGE_SIZE]


# --- the fake Langfuse client -------------------------------------------------------------------


@dataclass(frozen=True)
class AddedQueueItem:
    queue_id: str
    object_id: str
    object_type: AnnotationQueueObjectType


@dataclass
class FakeAnnotationQueuesApi:
    queues: list[AnnotationQueue] = field(default_factory=list)
    trace_ids_by_queue_id: dict[str, list[str]] = field(default_factory=dict)
    created_queues: list[AnnotationQueue] = field(default_factory=list)
    added_queue_items: list[AddedQueueItem] = field(default_factory=list)
    write_error: Exception | None = None

    def list_queues(self, *, page: int | None, limit: int | None) -> PaginatedAnnotationQueues:
        return PaginatedAnnotationQueues.model_validate(
            {
                "data": cut_numbered_page(self.queues, page),
                "meta": page_meta(page or 1, len(self.queues)),
            }
        )

    def create_queue(
        self, *, name: str, score_config_ids: Sequence[str], description: str | None
    ) -> AnnotationQueue:
        if self.write_error is not None:
            raise self.write_error
        created_queue = make_queue(f"queue-{len(self.queues) + 1}", name, list(score_config_ids))
        self.queues.append(created_queue)
        self.created_queues.append(created_queue)
        return created_queue

    def list_queue_items(
        self, queue_id: str, *, page: int | None, limit: int | None
    ) -> PaginatedAnnotationQueueItems:
        queue_items: list[AnnotationQueueItem] = []
        for trace_id in self.trace_ids_by_queue_id.get(queue_id, []):
            queue_items.append(make_queue_item(queue_id, trace_id))
        return PaginatedAnnotationQueueItems.model_validate(
            {
                "data": cut_numbered_page(queue_items, page),
                "meta": page_meta(page or 1, len(queue_items)),
            }
        )

    def create_queue_item(
        self, queue_id: str, *, object_id: str, object_type: AnnotationQueueObjectType
    ) -> AnnotationQueueItem:
        if self.write_error is not None:
            raise self.write_error
        self.added_queue_items.append(AddedQueueItem(queue_id, object_id, object_type))
        self.trace_ids_by_queue_id.setdefault(queue_id, []).append(object_id)
        return make_queue_item(queue_id, object_id)


@dataclass
class FakeScoreConfigsApi:
    score_configs: list[ScoreConfig]

    def get(self, *, page: int | None, limit: int | None) -> ScoreConfigs:
        return ScoreConfigs.model_validate(
            {
                "data": cut_numbered_page(self.score_configs, page),
                "meta": page_meta(page or 1, len(self.score_configs)),
            }
        )


@dataclass
class FakeGradingQueueApi:
    experiments: FakeExperimentsApi
    annotation_queues: FakeAnnotationQueuesApi
    score_configs: FakeScoreConfigsApi
    scores: FakeScoresApi


@dataclass
class FakeGradingQueueLangfuse:
    api: FakeGradingQueueApi
    datasets_by_name: dict[str, FakeDataset]

    def get_dataset(self, name: str) -> FakeDataset:
        if name not in self.datasets_by_name:
            raise NotFoundError(body="not found")
        return self.datasets_by_name[name]


def moved_into_run(experiment_item: ExperimentItem, experiment: Experiment) -> ExperimentItem:
    return change_experiment_item(experiment_item, {"experiment_id": experiment.id})


def two_score_configs_and_an_unrelated_one() -> list[ScoreConfig]:
    return [
        make_score_config("config-other", "human-ending-pays-off-hook"),
        make_score_config(EASY_TO_UNDERSTAND_CONFIG_ID, "human-easy-to-understand"),
        make_score_config(GROUNDING_CONFIG_ID, "human-script-grounding"),
    ]


def langfuse_with_stress_run() -> FakeGradingQueueLangfuse:
    """The run's three experiment items, listed by Langfuse in an order unlike the dataset's."""
    experiment = make_experiment(RUN_NAME, "2026-12-02T10:00:00Z")
    data_test_langfuse = make_langfuse_client(
        experiments=[experiment],
        experiment_items=[
            moved_into_run(el_nino_experiment_item(), experiment),
            moved_into_run(weathernext_experiment_item(), experiment),
            moved_into_run(marathon_failed_experiment_item(), experiment),
        ],
    )
    return FakeGradingQueueLangfuse(
        api=FakeGradingQueueApi(
            experiments=data_test_langfuse.api.experiments,
            annotation_queues=FakeAnnotationQueuesApi(
                queues=[
                    make_queue("queue-a", "someone else's queue", []),
                    make_queue("queue-b", "another queue", []),
                ]
            ),
            score_configs=FakeScoreConfigsApi(
                score_configs=two_score_configs_and_an_unrelated_one()
            ),
            scores=FakeScoresApi(),
        ),
        datasets_by_name=data_test_langfuse.datasets_by_name,
    )


def run_command(argv: list[str], langfuse_client: FakeGradingQueueLangfuse) -> int:
    return main(argv, connect=lambda: langfuse_client)


def never_connected() -> FakeGradingQueueLangfuse:
    raise AssertionError("bad arguments must not connect to anything")


# --- the dry run --------------------------------------------------------------------------------


def test_a_dry_run_lists_the_scripts_in_order_and_writes_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = langfuse_with_stress_run()

    assert run_command(["--run", RUN_LABEL], langfuse_client) == 0

    printed = capsys.readouterr().out
    assert f"Run: {RUN_NAME}" in printed
    assert "2. What does Google's new WeatherNext 3" in printed
    assert printed.index("2. What does Google") < printed.index("3. ")
    assert "Dry run: nothing was written" in printed
    assert langfuse_client.api.annotation_queues.created_queues == []
    assert langfuse_client.api.annotation_queues.added_queue_items == []


def test_a_dry_run_counts_the_scripts_already_in_an_existing_queue(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = langfuse_with_stress_run()
    queues_api = langfuse_client.api.annotation_queues
    queues_api.queues.append(make_queue("queue-existing", QUEUE_NAME, []))
    queues_api.trace_ids_by_queue_id["queue-existing"] = [WEATHERNEXT_TRACE_ID]

    assert run_command(["--run", RUN_LABEL], langfuse_client) == 0

    assert "Would add 1 (3); 1 in the queue already" in capsys.readouterr().out
    assert queues_api.added_queue_items == []


def test_a_dry_run_says_a_new_queue_would_be_created(capsys: pytest.CaptureFixture[str]) -> None:
    assert run_command(["--run", RUN_LABEL], langfuse_with_stress_run()) == 0

    printed = capsys.readouterr().out
    assert f"{QUEUE_NAME} doesn't exist yet" in printed
    assert "Would add 2 (2, 3); 0 in the queue already" in printed


# --- --apply ------------------------------------------------------------------------------------


def test_apply_creates_the_queue_with_the_score_configs_and_adds_the_traces_in_order(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = langfuse_with_stress_run()
    queues_api = langfuse_client.api.annotation_queues

    assert run_command(["--run", RUN_LABEL, "--apply"], langfuse_client) == 0

    [created_queue] = queues_api.created_queues
    assert created_queue.name == QUEUE_NAME
    assert created_queue.score_config_ids == [EASY_TO_UNDERSTAND_CONFIG_ID, GROUNDING_CONFIG_ID]
    assert queues_api.added_queue_items == [
        AddedQueueItem(created_queue.id, WEATHERNEXT_TRACE_ID, TRACE_OBJECT_TYPE),
        AddedQueueItem(created_queue.id, EL_NINO_TRACE_ID, TRACE_OBJECT_TYPE),
    ]
    assert f"Created queue {QUEUE_NAME}" in capsys.readouterr().out


def test_a_failed_script_is_left_out_of_the_queue_and_listed(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = langfuse_with_stress_run()

    assert run_command(["--run", RUN_LABEL, "--apply"], langfuse_client) == 0

    added_trace_ids = [
        added.object_id for added in langfuse_client.api.annotation_queues.added_queue_items
    ]
    assert MARATHON_TRACE_ID not in added_trace_ids
    printed = capsys.readouterr().out
    assert "Left out (no script): 1 script" in printed
    assert "openrouter:write_script: credits (402)" in printed


def test_an_existing_queue_is_reused_and_only_missing_traces_are_added(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = langfuse_with_stress_run()
    queues_api = langfuse_client.api.annotation_queues
    # Listed third, so it is on the second page of queues.
    queues_api.queues.append(
        make_queue(
            "queue-existing", QUEUE_NAME, [EASY_TO_UNDERSTAND_CONFIG_ID, GROUNDING_CONFIG_ID]
        )
    )
    queues_api.trace_ids_by_queue_id["queue-existing"] = [WEATHERNEXT_TRACE_ID]

    assert run_command(["--run", RUN_LABEL, "--apply"], langfuse_client) == 0

    assert queues_api.created_queues == []
    assert queues_api.added_queue_items == [
        AddedQueueItem("queue-existing", EL_NINO_TRACE_ID, TRACE_OBJECT_TYPE)
    ]
    assert f"Using the existing queue {QUEUE_NAME}" in capsys.readouterr().out


def test_running_it_again_adds_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    langfuse_client = langfuse_with_stress_run()
    queues_api = langfuse_client.api.annotation_queues
    run_command(["--run", RUN_LABEL, "--apply"], langfuse_client)
    added_the_first_time = list(queues_api.added_queue_items)
    capsys.readouterr()

    assert run_command(["--run", RUN_LABEL, "--apply"], langfuse_client) == 0

    assert queues_api.added_queue_items == added_the_first_time
    assert len(queues_api.created_queues) == 1
    assert "Added 0 scripts" in capsys.readouterr().out


def test_queue_items_already_in_are_found_across_pages() -> None:
    langfuse_client = langfuse_with_stress_run()
    queues_api = langfuse_client.api.annotation_queues
    queues_api.queues.append(make_queue("queue-existing", QUEUE_NAME, []))
    # Two other traces fill the first page of items, so the run's traces are on the second.
    queues_api.trace_ids_by_queue_id["queue-existing"] = [
        "other-trace-1",
        "other-trace-2",
        WEATHERNEXT_TRACE_ID,
        EL_NINO_TRACE_ID,
    ]

    assert run_command(["--run", RUN_LABEL, "--apply"], langfuse_client) == 0

    assert queues_api.added_queue_items == []


def test_scores_chooses_other_score_configs() -> None:
    langfuse_client = langfuse_with_stress_run()

    exit_code = run_command(
        ["--run", RUN_LABEL, "--scores", "human-script-grounding", "--apply"], langfuse_client
    )

    assert exit_code == 0
    [created_queue] = langfuse_client.api.annotation_queues.created_queues
    assert created_queue.score_config_ids == [GROUNDING_CONFIG_ID]


# --- scripts that already have the scores ------------------------------------------------------


def give_score(langfuse_client: FakeGradingQueueLangfuse, score_name: str, trace_id: str) -> None:
    langfuse_client.api.scores.stored_scores.append(
        make_stored_score(
            score_id=f"{trace_id}-{score_name}", score_name=score_name, trace_id=trace_id
        )
    )


def test_a_script_with_every_listed_score_is_left_out_and_listed(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = langfuse_with_stress_run()
    # Unrelated scores first, so the one that matters is on the second page.
    give_score(langfuse_client, EASY_TO_UNDERSTAND, "another-trace")
    give_score(langfuse_client, GROUNDING, WEATHERNEXT_TRACE_ID)
    give_score(langfuse_client, EASY_TO_UNDERSTAND, WEATHERNEXT_TRACE_ID)

    exit_code = run_command(
        ["--run", RUN_LABEL, "--scores", EASY_TO_UNDERSTAND, "--apply"], langfuse_client
    )

    assert exit_code == 0
    [created_queue] = langfuse_client.api.annotation_queues.created_queues
    assert langfuse_client.api.annotation_queues.added_queue_items == [
        AddedQueueItem(created_queue.id, EL_NINO_TRACE_ID, TRACE_OBJECT_TYPE)
    ]
    printed = capsys.readouterr().out
    assert f"Already graded, left out: 2 ({EASY_TO_UNDERSTAND})" in printed
    assert "Added 1 script" in printed


def test_a_script_with_some_of_the_scores_is_added_with_a_warning(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = langfuse_with_stress_run()
    give_score(langfuse_client, GROUNDING, EL_NINO_TRACE_ID)

    assert run_command(["--run", RUN_LABEL, "--apply"], langfuse_client) == 0

    added_trace_ids = [
        added.object_id for added in langfuse_client.api.annotation_queues.added_queue_items
    ]
    assert added_trace_ids == [WEATHERNEXT_TRACE_ID, EL_NINO_TRACE_ID]
    printed = capsys.readouterr().out
    assert f"script 3 already has {GROUNDING}; grade only the others" in printed
    assert "Already graded, left out" not in printed


def test_a_dry_run_leaves_out_the_scripts_already_graded(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = langfuse_with_stress_run()
    give_score(langfuse_client, EASY_TO_UNDERSTAND, WEATHERNEXT_TRACE_ID)

    assert run_command(["--run", RUN_LABEL, "--scores", EASY_TO_UNDERSTAND], langfuse_client) == 0

    printed = capsys.readouterr().out
    assert f"Already graded, left out: 2 ({EASY_TO_UNDERSTAND})" in printed
    assert "Scripts to grade: 1 of 3" in printed
    assert "  2. What does Google" not in printed
    assert "Would add 1 (3); 0 in the queue already" in printed
    assert langfuse_client.api.annotation_queues.added_queue_items == []


def test_with_nothing_graded_every_script_is_added_and_each_score_name_is_read(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = langfuse_with_stress_run()
    give_score(langfuse_client, EASY_TO_UNDERSTAND, "another-trace")

    assert run_command(["--run", RUN_LABEL, "--apply"], langfuse_client) == 0

    assert len(langfuse_client.api.annotation_queues.added_queue_items) == 2
    printed = capsys.readouterr().out
    assert "Already graded" not in printed
    assert "already has" not in printed
    read_score_names = {request.name for request in langfuse_client.api.scores.requests}
    assert read_score_names == {EASY_TO_UNDERSTAND, GROUNDING}
    for request in langfuse_client.api.scores.requests:
        assert request.trace_id is not None
        assert set(request.trace_id.split(",")) == {WEATHERNEXT_TRACE_ID, EL_NINO_TRACE_ID}


@pytest.mark.parametrize("extra_arguments", [[], ["--apply"]])
def test_a_langfuse_error_while_reading_scores_exits_2_without_printing_it(
    extra_arguments: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    langfuse_client = langfuse_with_stress_run()
    langfuse_client.api.scores.error = RuntimeError(SECRET_IN_ERROR)

    assert run_command(["--run", RUN_LABEL, *extra_arguments], langfuse_client) == 2

    printed = capsys.readouterr().out
    assert SECRET_IN_ERROR not in printed
    assert "RuntimeError" in printed
    assert langfuse_client.api.annotation_queues.created_queues == []
    assert langfuse_client.api.annotation_queues.added_queue_items == []


# --- refusals and errors ------------------------------------------------------------------------


def test_a_missing_score_config_exits_2_names_it_and_writes_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = langfuse_with_stress_run()

    exit_code = run_command(
        ["--run", RUN_LABEL, "--scores", "human-easy-to-understand,human-made-up", "--apply"],
        langfuse_client,
    )

    assert exit_code == 2
    assert "human-made-up" in capsys.readouterr().out
    assert langfuse_client.api.annotation_queues.created_queues == []
    assert langfuse_client.api.annotation_queues.added_queue_items == []


def test_an_archived_score_config_counts_as_missing(capsys: pytest.CaptureFixture[str]) -> None:
    langfuse_client = langfuse_with_stress_run()
    langfuse_client.api.score_configs.score_configs = [
        make_score_config(EASY_TO_UNDERSTAND_CONFIG_ID, "human-easy-to-understand"),
        make_score_config(GROUNDING_CONFIG_ID, "human-script-grounding", is_archived=True),
    ]

    assert run_command(["--run", RUN_LABEL, "--apply"], langfuse_client) == 2

    assert "human-script-grounding" in capsys.readouterr().out
    assert langfuse_client.api.annotation_queues.created_queues == []


def test_a_run_that_doesnt_exist_exits_2_and_names_it(capsys: pytest.CaptureFixture[str]) -> None:
    assert run_command(["--run", "no-such-run"], langfuse_with_stress_run()) == 2

    assert "no-such-run" in capsys.readouterr().out


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["--nope"],
        ["--run", "   "],
        ["--run", RUN_LABEL, "--scores", ""],
        ["--run", RUN_LABEL, "--scores", "human-easy-to-understand,,"],
    ],
)
def test_bad_arguments_exit_1_without_connecting(arguments: list[str]) -> None:
    assert main(arguments, connect=never_connected) == 1


def test_help_exits_0() -> None:
    assert main(["--help"], connect=never_connected) == 0


def test_missing_settings_exit_2(capsys: pytest.CaptureFixture[str]) -> None:
    def connect_without_settings() -> FakeGradingQueueLangfuse:
        raise ConfigError("LANGFUSE_PUBLIC_KEY is not set")

    assert main(["--run", RUN_LABEL], connect=connect_without_settings) == 2

    assert "LANGFUSE_PUBLIC_KEY is not set" in capsys.readouterr().out


def raise_langfuse_error(*args: object, **kwargs: object) -> NoReturn:
    raise RuntimeError(SECRET_IN_ERROR)


def test_a_langfuse_error_while_reading_exits_2_without_printing_it(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    langfuse_client = langfuse_with_stress_run()
    monkeypatch.setattr(langfuse_client.api.score_configs, "get", raise_langfuse_error)

    assert run_command(["--run", RUN_LABEL, "--apply"], langfuse_client) == 2

    printed = capsys.readouterr().out
    assert SECRET_IN_ERROR not in printed
    assert "RuntimeError" in printed


def test_a_langfuse_error_while_writing_exits_2_says_a_rerun_is_safe_and_hides_the_text(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = langfuse_with_stress_run()
    langfuse_client.api.annotation_queues.write_error = RuntimeError(SECRET_IN_ERROR)

    assert run_command(["--run", RUN_LABEL, "--apply"], langfuse_client) == 2

    printed = capsys.readouterr().out
    assert SECRET_IN_ERROR not in printed
    assert "running it again is safe" in printed
