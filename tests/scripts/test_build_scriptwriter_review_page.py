"""The build_scriptwriter_review_page command: arguments, the page it writes, output, exit codes.

Langfuse is a fake built on the one in ``tests/scriptwriter/test_review_page_data.py``, with a
projects API added for the trace links, so nothing here touches the network.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn

import pytest
from langfuse.api import Experiment, ExperimentItem, NotFoundError, Projects
from langfuse.api.core.api_error import ApiError

from scripts.build_scriptwriter_review_page import ReviewPageConnections, main, safe_file_name
from simone.config import ConfigError
from tests.scriptwriter.test_review_page_data import (
    MARATHON_DATASET_ITEM_ID,
    RUN_METADATA,
    FakeDataset,
    FakeExperimentsApi,
    change_experiment_item,
    el_nino_experiment_item,
    make_experiment,
    make_langfuse_client,
    weathernext_experiment_item,
)

LANGFUSE_BASE_URL = "https://langfuse.example/"
PROJECT_ID = "project-1"
RUN_NAME = "scriptwriter-baseline - 2026-11-30T14:51:10.153636Z"
SECRET_IN_ERROR = "secret response body"


@dataclass
class FakeProjectsApi:
    project_ids: list[str]

    def get(self) -> Projects:
        projects: list[dict[str, object]] = []
        for project_id in self.project_ids:
            projects.append(
                {
                    "id": project_id,
                    "name": "simone",
                    "organization": {"id": "organization-1", "name": "me"},
                    "metadata": {},
                }
            )
        return Projects.model_validate({"data": projects})


@dataclass
class FakeLangfuseApi:
    experiments: FakeExperimentsApi
    projects: FakeProjectsApi


@dataclass
class FakeReviewPageLangfuse:
    """The fake Langfuse client of the data tests, with a projects API added."""

    api: FakeLangfuseApi
    datasets_by_name: dict[str, FakeDataset]

    def get_dataset(self, name: str) -> FakeDataset:
        if name not in self.datasets_by_name:
            raise NotFoundError(body="not found")
        return self.datasets_by_name[name]


def make_review_page_langfuse(
    experiments: list[Experiment], experiment_items: list[ExperimentItem]
) -> FakeReviewPageLangfuse:
    """A fake with the dataset's three items, and the given runs and experiment items."""
    data_test_langfuse = make_langfuse_client(
        experiments=experiments, experiment_items=experiment_items
    )
    return FakeReviewPageLangfuse(
        api=FakeLangfuseApi(
            experiments=data_test_langfuse.api.experiments,
            projects=FakeProjectsApi(project_ids=[PROJECT_ID]),
        ),
        datasets_by_name=data_test_langfuse.datasets_by_name,
    )


def baseline_experiment() -> Experiment:
    return make_experiment(RUN_NAME, "2026-11-30T14:51:10Z", metadata=RUN_METADATA)


def moved_into_run(experiment_item: ExperimentItem, experiment: Experiment) -> ExperimentItem:
    return change_experiment_item(experiment_item, {"experiment_id": experiment.id})


def langfuse_with_baseline_run(*, experiment_item_count: int = 3) -> FakeReviewPageLangfuse:
    """The baseline run with the first ``experiment_item_count`` of its three briefs read back."""
    experiment = baseline_experiment()
    all_experiment_items = [
        moved_into_run(weathernext_experiment_item(), experiment),
        moved_into_run(el_nino_experiment_item(), experiment),
        moved_into_run(
            change_experiment_item(
                weathernext_experiment_item(), {"experiment_item_id": MARATHON_DATASET_ITEM_ID}
            ),
            experiment,
        ),
    ]
    return make_review_page_langfuse([experiment], all_experiment_items[:experiment_item_count])


def connections_to(langfuse_client: FakeReviewPageLangfuse) -> ReviewPageConnections:
    return ReviewPageConnections(
        langfuse_client=langfuse_client, langfuse_base_url=LANGFUSE_BASE_URL
    )


def never_connected() -> ReviewPageConnections:
    raise AssertionError("bad arguments must not connect to anything")


def run_command(arguments: list[str], langfuse_client: FakeReviewPageLangfuse) -> int:
    return main(arguments, connect=lambda: connections_to(langfuse_client))


@pytest.fixture(autouse=True)
def work_in_temporary_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The default output folder is relative, so each test writes inside its own folder."""
    monkeypatch.chdir(tmp_path)
    return tmp_path


# --- arguments ----------------------------------------------------------------------------------


@pytest.mark.parametrize("arguments", [[], ["a", "b"], ["  "], ["baseline", "--out"]])
def test_bad_arguments_exit_1_without_connecting(arguments: list[str]) -> None:
    assert main(arguments, connect=never_connected) == 1


def test_help_exits_0() -> None:
    assert main(["--help"], connect=never_connected) == 0


# --- a page written -----------------------------------------------------------------------------


def test_the_page_is_written_to_reviews_with_the_run_date_and_label_in_its_name(
    work_in_temporary_folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    exit_code = run_command(["scriptwriter-baseline"], langfuse_with_baseline_run())

    page_path = work_in_temporary_folder / "reviews" / "2026-11-30-scriptwriter-baseline.html"
    assert exit_code == 0
    assert page_path.is_file()
    printed = capsys.readouterr().out
    assert "reviews/2026-11-30-scriptwriter-baseline.html" in printed
    assert "Found 3 of 3 briefs" in printed
    assert "Warning" not in printed


def test_the_page_holds_each_brief_and_links_to_its_trace_in_the_project(
    work_in_temporary_folder: Path,
) -> None:
    run_command(["scriptwriter-baseline"], langfuse_with_baseline_run())

    page_html = (
        work_in_temporary_folder / "reviews" / "2026-11-30-scriptwriter-baseline.html"
    ).read_text(encoding="utf-8")
    assert 'id="brief-3"' in page_html
    trace_id = weathernext_experiment_item().trace_id
    assert f'href="https://langfuse.example/project/{PROJECT_ID}/traces/{trace_id}"' in page_html


def test_the_full_run_name_works_too_and_out_chooses_the_path(
    work_in_temporary_folder: Path,
) -> None:
    exit_code = run_command(
        [RUN_NAME, "--out", "elsewhere/page.html"], langfuse_with_baseline_run()
    )

    assert exit_code == 0
    assert (work_in_temporary_folder / "elsewhere" / "page.html").is_file()
    assert not (work_in_temporary_folder / "reviews").exists()


def test_fewer_briefs_than_the_dataset_prints_a_warning(
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = run_command(
        ["scriptwriter-baseline"], langfuse_with_baseline_run(experiment_item_count=2)
    )

    printed = capsys.readouterr().out
    assert exit_code == 0
    assert "Found 2 of 3 briefs" in printed
    assert "Warning" in printed
    assert "still" in printed


@pytest.mark.parametrize(
    ("run_name", "expected_file_name"),
    [
        ("scriptwriter-baseline - 2026-11-30T14:51:10.153636Z", "scriptwriter-baseline"),
        ("baseline", "baseline"),
        ("my run: v2/b - 2026-11-30T14:51:10Z", "my-run-v2-b"),
        ("odd - not a timestamp", "odd-not-a-timestamp"),
        ("..", "run"),
        ("::", "run"),
    ],
)
def test_the_file_name_drops_the_timestamp_and_any_unsafe_characters(
    run_name: str, expected_file_name: str
) -> None:
    assert safe_file_name(run_name) == expected_file_name


# --- couldn't start -----------------------------------------------------------------------------


def test_no_run_with_the_label_exits_2_and_names_it(capsys: pytest.CaptureFixture[str]) -> None:
    exit_code = run_command(["nothing-like-it"], langfuse_with_baseline_run())

    printed = capsys.readouterr().out
    assert exit_code == 2
    assert printed.startswith("Couldn't start:")
    assert "nothing-like-it" in printed


def test_missing_settings_exit_2(capsys: pytest.CaptureFixture[str]) -> None:
    def connect_without_settings() -> ReviewPageConnections:
        raise ConfigError("missing required environment variable LANGFUSE_BASE_URL")

    exit_code = main(["baseline"], connect=connect_without_settings)

    assert exit_code == 2
    assert "Couldn't start: missing required environment variable LANGFUSE_BASE_URL" in (
        capsys.readouterr().out
    )


def raise_langfuse_error(*args: object, **kwargs: object) -> NoReturn:
    raise ApiError(status_code=500, body=SECRET_IN_ERROR)


@pytest.mark.parametrize(
    "broken_call", ["get_dataset", "experiments.list", "experiments.list_items", "projects.get"]
)
def test_a_langfuse_error_exits_2_without_printing_the_response(
    broken_call: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    langfuse_client = langfuse_with_baseline_run()
    broken_objects: dict[str, object] = {
        "get_dataset": langfuse_client,
        "experiments.list": langfuse_client.api.experiments,
        "experiments.list_items": langfuse_client.api.experiments,
        "projects.get": langfuse_client.api.projects,
    }
    monkeypatch.setattr(
        broken_objects[broken_call], broken_call.split(".")[-1], raise_langfuse_error
    )

    exit_code = run_command(["scriptwriter-baseline"], langfuse_client)

    printed = capsys.readouterr().out
    assert exit_code == 2
    assert printed.startswith("Couldn't start:")
    assert "ApiError" in printed
    assert SECRET_IN_ERROR not in printed
    assert not Path("reviews").exists()


def test_a_key_with_no_project_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    langfuse_client = langfuse_with_baseline_run()
    langfuse_client.api.projects.project_ids = []

    exit_code = run_command(["scriptwriter-baseline"], langfuse_client)

    assert exit_code == 2
    assert "Couldn't start:" in capsys.readouterr().out
