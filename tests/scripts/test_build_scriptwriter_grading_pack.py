"""The build_scriptwriter_grading_pack command: arguments, the page it writes, exit codes.

Langfuse is the fake from ``tests/scriptwriter/test_review_page_data.py``, so nothing here
touches the network. The run holds the marathon brief (its script failed), then WeatherNext,
then El Niño.
"""

from pathlib import Path
from typing import NoReturn

import pytest
from langfuse.api import Experiment, ExperimentItem
from langfuse.api.core.api_error import ApiError

from agents.scriptwriter.review_page_data import ReviewPageLangfuseClient
from core.config import ConfigError
from scripts.build_scriptwriter_grading_pack import main
from tests.scriptwriter.test_review_page_data import (
    FakeLangfuseClient,
    change_experiment_item,
    el_nino_experiment_item,
    make_experiment,
    make_langfuse_client,
    marathon_failed_experiment_item,
    weathernext_experiment_item,
)

RUN_NAME = "scriptwriter-v3-on-stress-test-round-1 - 2026-12-02T10:00:00.000000Z"
RUN_LABEL = "scriptwriter-v3-on-stress-test-round-1"
EXPECTED_PAGE_PATH = Path(
    "reviews/2026-12-02-scriptwriter-v3-on-stress-test-round-1-ending-grading-pack.html"
)
EXPECTED_EASY_PAGE_PATH = Path(
    "reviews/2026-12-02-scriptwriter-v3-on-stress-test-round-1-easy-to-understand-grading-pack.html"
)
SECRET_IN_ERROR = "secret response body"


def moved_into_run(experiment_item: ExperimentItem, experiment: Experiment) -> ExperimentItem:
    return change_experiment_item(experiment_item, {"experiment_id": experiment.id})


def langfuse_with_three_script_run() -> FakeLangfuseClient:
    experiment = make_experiment(RUN_NAME, "2026-12-02T10:00:00Z")
    return make_langfuse_client(
        experiments=[experiment],
        experiment_items=[
            moved_into_run(el_nino_experiment_item(), experiment),
            moved_into_run(weathernext_experiment_item(), experiment),
            moved_into_run(marathon_failed_experiment_item(), experiment),
        ],
    )


def never_connected() -> ReviewPageLangfuseClient:
    raise AssertionError("bad arguments must not connect to anything")


def run_command(arguments: list[str], langfuse_client: FakeLangfuseClient) -> int:
    return main(arguments, connect=lambda: langfuse_client)


@pytest.fixture(autouse=True)
def work_in_temporary_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The output folder is relative, so each test writes inside its own folder."""
    monkeypatch.chdir(tmp_path)
    return tmp_path


# --- arguments ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["--run"],
        ["--run", "  "],
        [RUN_LABEL],
        ["--run", RUN_LABEL, "extra"],
        ["--run", RUN_LABEL, "--rubric", "hook_grabs_attention"],
        ["--run", RUN_LABEL, "--rubric"],
    ],
)
def test_bad_arguments_exit_1_without_connecting(arguments: list[str]) -> None:
    assert main(arguments, connect=never_connected) == 1


def test_help_exits_0() -> None:
    assert main(["--help"], connect=never_connected) == 0


# --- the page written -----------------------------------------------------------------------------


def test_the_page_is_written_to_reviews_with_the_run_date_and_label_and_counts_are_printed(
    work_in_temporary_folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    exit_code = run_command(["--run", RUN_LABEL], langfuse_with_three_script_run())

    printed = capsys.readouterr().out
    assert exit_code == 0
    assert (work_in_temporary_folder / EXPECTED_PAGE_PATH).is_file()
    assert str(EXPECTED_PAGE_PATH) in printed
    assert RUN_NAME in printed
    assert "Scripts to grade: 2" in printed
    assert "Left out: 1" in printed


def test_the_page_holds_the_written_scripts_and_lists_the_failed_one(
    work_in_temporary_folder: Path,
) -> None:
    run_command(["--run", RUN_NAME], langfuse_with_three_script_run())

    page_html = (work_in_temporary_folder / EXPECTED_PAGE_PATH).read_text(encoding="utf-8")
    assert "Script 2" in page_html
    assert "Script 3" in page_html
    assert "Script 1" not in page_html
    assert "Not included" in page_html
    assert "ending_pays_off_hook" in page_html


def test_the_easy_to_understand_rubric_writes_its_own_page(
    work_in_temporary_folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    exit_code = run_command(
        ["--run", RUN_LABEL, "--rubric", "easy_to_understand"], langfuse_with_three_script_run()
    )

    assert exit_code == 0
    assert str(EXPECTED_EASY_PAGE_PATH) in capsys.readouterr().out
    assert not (work_in_temporary_folder / EXPECTED_PAGE_PATH).exists()
    page_html = (work_in_temporary_folder / EXPECTED_EASY_PAGE_PATH).read_text(encoding="utf-8")
    assert "easy_to_understand" in page_html
    assert "ending_starts_at" not in page_html
    assert "Script 2" in page_html


def test_the_ending_rubric_can_be_named_and_keeps_its_file_name(
    work_in_temporary_folder: Path,
) -> None:
    exit_code = run_command(
        ["--run", RUN_LABEL, "--rubric", "ending_pays_off_hook"], langfuse_with_three_script_run()
    )

    assert exit_code == 0
    assert (work_in_temporary_folder / EXPECTED_PAGE_PATH).is_file()


# --- couldn't start -------------------------------------------------------------------------------


def test_no_run_with_the_label_exits_2_and_names_it(capsys: pytest.CaptureFixture[str]) -> None:
    exit_code = run_command(["--run", "nothing-like-it"], langfuse_with_three_script_run())

    printed = capsys.readouterr().out
    assert exit_code == 2
    assert printed.startswith("Couldn't start:")
    assert "nothing-like-it" in printed
    assert not Path("reviews").exists()


def test_missing_settings_exit_2(capsys: pytest.CaptureFixture[str]) -> None:
    def connect_without_settings() -> ReviewPageLangfuseClient:
        raise ConfigError("missing required environment variable LANGFUSE_BASE_URL")

    exit_code = main(["--run", RUN_LABEL], connect=connect_without_settings)

    assert exit_code == 2
    assert "Couldn't start: missing required environment variable LANGFUSE_BASE_URL" in (
        capsys.readouterr().out
    )


def raise_langfuse_error(*args: object, **kwargs: object) -> NoReturn:
    raise ApiError(status_code=500, body=SECRET_IN_ERROR)


@pytest.mark.parametrize("broken_call", ["get_dataset", "experiments.list"])
def test_a_langfuse_error_exits_2_without_printing_the_response(
    broken_call: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    langfuse_client = langfuse_with_three_script_run()
    broken_objects: dict[str, object] = {
        "get_dataset": langfuse_client,
        "experiments.list": langfuse_client.api.experiments,
    }
    monkeypatch.setattr(
        broken_objects[broken_call], broken_call.split(".")[-1], raise_langfuse_error
    )

    exit_code = run_command(["--run", RUN_LABEL], langfuse_client)

    printed = capsys.readouterr().out
    assert exit_code == 2
    assert printed.startswith("Couldn't start:")
    assert "ApiError" in printed
    assert SECRET_IN_ERROR not in printed
    assert not Path("reviews").exists()
