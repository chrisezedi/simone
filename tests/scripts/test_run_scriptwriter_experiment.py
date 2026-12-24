"""The run_scriptwriter_experiment command: push the prompt, write the scripts, build the page.

Every service is a fake, built from the fakes of the three commands this one joins together
(``push_prompts``, ``run_scriptwriter`` and ``build_scriptwriter_review_page``), so nothing here
touches the network or a paid model. The clock is a fake too: sleeping moves it on at once.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from langfuse.api import Experiment

from core.config import ConfigError
from scripts.build_scriptwriter_review_page import ReviewPageConnections
from scripts.run_scriptwriter import ScriptwriterConnections
from scripts.run_scriptwriter_experiment import Clock, ExperimentConnections, main
from tests.scripts.test_build_scriptwriter_review_page import (
    FakeReviewPageLangfuse,
    make_review_page_langfuse,
    moved_into_run,
)
from tests.scriptwriter.small_script_prompts import (
    SCRIPT_PROMPT_FILES,
    SCRIPT_PROMPTS_IN_PRODUCTION,
    WHY_STORY_TEXT,
)
from tests.scriptwriter.test_review_page_data import (
    RUN_METADATA,
    STRESS_TEST_DATASET_ID,
    add_stress_test_dataset,
    el_nino_experiment_item,
    make_experiment,
    weathernext_experiment_item,
)
from tests.scriptwriter.test_run_on_dataset import (
    STRESS_TEST_DATASET_NAME,
    FakeExperimentLangfuse,
    FakeLLMClient,
    langfuse_with_dataset,
    two_briefs,
)
from tests.test_prompt_sync import FakeLangfuse as FakePromptLangfuse
from tests.test_prompt_sync import make_agent_folder, write

SIMONE_PROMPT_TEXT = "You extract facts."
RUN_LABEL = "scriptwriter-v2"
# The fake Langfuse experiment adds this timestamp to every run name, as the real one does.
FULL_RUN_NAME = f"{RUN_LABEL} - 2026-11-30T14:30:00.000000Z"
PAGE_PATH = Path("reviews") / f"2026-11-30-{RUN_LABEL}.html"
COMMIT_MESSAGE = "abc1234"
STARTED_AT = datetime(2026, 11, 30, 14, 30, 0)


@dataclass
class FakeClock:
    """A clock whose ``sleep`` returns at once and moves both the wall clock and the monotonic
    clock on. ``on_each_sleep`` lets a test change what Langfuse holds while the command waits.
    """

    wall_clock_time: datetime = STARTED_AT
    monotonic_seconds: float = 1000.0
    seconds_slept: list[float] = field(default_factory=list)
    on_each_sleep: Callable[[], None] = lambda: None

    def now(self) -> datetime:
        return self.wall_clock_time

    def read_monotonic_seconds(self) -> float:
        return self.monotonic_seconds

    def sleep(self, seconds: float) -> None:
        self.seconds_slept.append(seconds)
        self.wall_clock_time += timedelta(seconds=seconds)
        self.monotonic_seconds += seconds
        self.on_each_sleep()

    def as_clock(self) -> Clock:
        return Clock(
            now=self.now, read_monotonic_seconds=self.read_monotonic_seconds, sleep=self.sleep
        )


def scriptwriter_v2_experiment() -> Experiment:
    return make_experiment(FULL_RUN_NAME, "2026-11-30T14:30:00Z", metadata=RUN_METADATA)


def review_page_langfuse_with_briefs_received(received_brief_count: int) -> FakeReviewPageLangfuse:
    """The run as Langfuse holds it after taking in the first ``received_brief_count`` of its
    two briefs."""
    experiment = scriptwriter_v2_experiment()
    both_experiment_items = [
        moved_into_run(weathernext_experiment_item(), experiment),
        moved_into_run(el_nino_experiment_item(), experiment),
    ]
    return make_review_page_langfuse([experiment], both_experiment_items[:received_brief_count])


def receive_one_more_brief(review_page_langfuse: FakeReviewPageLangfuse) -> None:
    """Langfuse takes in the run's next brief, as it does a few seconds after a run ends."""
    experiments_api = review_page_langfuse.api.experiments
    experiment = experiments_api.experiments[0]
    all_experiment_items = [
        moved_into_run(weathernext_experiment_item(), experiment),
        moved_into_run(el_nino_experiment_item(), experiment),
    ]
    received_count = len(experiments_api.experiment_items)
    experiments_api.experiment_items = all_experiment_items[: received_count + 1]


@dataclass
class FakeServices:
    """Everything the command connects to, with the order in which things happened."""

    # One fake for both pushing and fetching prompts, so a pushed prompt is what the run reads.
    prompt_langfuse: FakePromptLangfuse = field(
        default_factory=lambda: FakePromptLangfuse(
            live={**SCRIPT_PROMPTS_IN_PRODUCTION, "scriptwriter/why_story": (2, "an older story")}
        )
    )
    experiment_langfuse: FakeExperimentLangfuse = field(
        default_factory=lambda: langfuse_with_dataset(two_briefs())
    )
    llm_client: FakeLLMClient = field(default_factory=FakeLLMClient)
    review_page_langfuse: FakeReviewPageLangfuse = field(
        default_factory=lambda: review_page_langfuse_with_briefs_received(2)
    )
    clock: FakeClock = field(default_factory=FakeClock)
    events: list[str] = field(default_factory=list)

    def connect(self) -> ExperimentConnections:
        return ExperimentConnections(
            prompt_sync_client=self.prompt_langfuse,
            scriptwriter_connections=ScriptwriterConnections(
                llm_client=self.llm_client,
                langfuse_client=self.experiment_langfuse,
                prompt_fetcher=self.prompt_langfuse,
                send_pending_traces_to_langfuse=self.record_traces_sent,
            ),
            review_page_connections=ReviewPageConnections(
                langfuse_client=self.review_page_langfuse,
                langfuse_base_url="https://langfuse.example",
            ),
        )

    def record_traces_sent(self) -> None:
        self.events.append("traces sent")

    def record_sleep(self) -> None:
        self.events.append("slept")


@pytest.fixture(autouse=True)
def prompts_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A prompts folder holding Simone's prompt and the scriptwriter's, never the repository's.

    The command also runs in this folder, so the page lands in a temporary reviews/ folder.
    """
    prompts_folder = tmp_path / "prompts"
    prompts_folder.mkdir()
    write(prompts_folder, {"extract.md": SIMONE_PROMPT_TEXT})
    write(make_agent_folder(prompts_folder, "scriptwriter"), SCRIPT_PROMPT_FILES)
    monkeypatch.setattr("scripts.run_scriptwriter_experiment.PROMPTS_FOLDER", prompts_folder)
    monkeypatch.chdir(tmp_path)
    return prompts_folder


def run_command(arguments: list[str], services: FakeServices) -> int:
    return main(
        arguments,
        connect=services.connect,
        clock=services.clock.as_clock(),
        commit_message=lambda: COMMIT_MESSAGE,
    )


def never_connected() -> ExperimentConnections:
    raise AssertionError("bad arguments must not connect to anything")


def printed_lines(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return capsys.readouterr().out.splitlines()


# --- arguments ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["--name"],
        ["--name", "   "],
        ["--name", RUN_LABEL, "--limit", "0"],
        ["--name", RUN_LABEL, "--limit", "two"],
        ["--name", RUN_LABEL, "extra"],
        ["--name", RUN_LABEL, "--dataset"],
        ["--name", RUN_LABEL, "--dataset", "v1-dev"],
    ],
)
def test_a_missing_or_blank_name_or_a_bad_limit_exits_1_without_connecting(
    arguments: list[str],
) -> None:
    exit_code = main(arguments, connect=never_connected, commit_message=lambda: COMMIT_MESSAGE)

    assert exit_code == 1


def test_help_exits_0() -> None:
    assert main(["--help"], connect=never_connected) == 0


# --- step 1: pushing the scriptwriter prompt ----------------------------------------------------


def test_only_the_scriptwriter_prompt_is_pushed_never_simones(
    capsys: pytest.CaptureFixture[str],
) -> None:
    services = FakeServices()

    exit_code = run_command(["--name", RUN_LABEL], services)

    assert exit_code == 0
    pushed_prompts = [
        (created_prompt.name, created_prompt.prompt, created_prompt.commit_message)
        for created_prompt in services.prompt_langfuse.created
    ]
    assert pushed_prompts == [("scriptwriter/why_story", WHY_STORY_TEXT, COMMIT_MESSAGE)]
    printed = capsys.readouterr().out
    assert "scriptwriter/why_story: pushed v3" in printed
    assert "simone/" not in printed


def test_an_unchanged_prompt_is_reported_and_the_run_goes_on(
    capsys: pytest.CaptureFixture[str],
) -> None:
    services = FakeServices(prompt_langfuse=FakePromptLangfuse(live=SCRIPT_PROMPTS_IN_PRODUCTION))

    exit_code = run_command(["--name", RUN_LABEL], services)

    assert exit_code == 0
    assert services.prompt_langfuse.created == []
    assert "scriptwriter/script_rules: unchanged v4" in capsys.readouterr().out
    assert len(services.experiment_langfuse.experiment_calls) == 1


def test_a_failed_push_stops_everything_before_any_model_call(
    capsys: pytest.CaptureFixture[str],
) -> None:
    services = FakeServices(
        prompt_langfuse=FakePromptLangfuse(create_error=ConnectionError("refused"))
    )

    exit_code = run_command(["--name", RUN_LABEL], services)

    assert exit_code == 2
    printed = capsys.readouterr().out
    assert "Stopped at step 1 of 3 (pushing the scriptwriter prompt): ConnectionError" in printed
    assert "refused" not in printed  # an error's own message could hold a response body
    assert services.experiment_langfuse.experiment_calls == []
    assert services.llm_client.system_messages == []
    assert not PAGE_PATH.exists()
    assert services.events == ["traces sent"]


def test_missing_settings_exit_2_before_anything_is_pushed(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def settings_missing() -> ExperimentConnections:
        raise ConfigError("missing required environment variable OPENROUTER_API_KEY")

    exit_code = main(
        ["--name", RUN_LABEL], connect=settings_missing, commit_message=lambda: COMMIT_MESSAGE
    )

    assert exit_code == 2
    assert (
        "Couldn't start: missing required environment variable OPENROUTER_API_KEY"
        in capsys.readouterr().out
    )


# --- step 2: writing the scripts ----------------------------------------------------------------


def test_each_brief_is_written_and_the_run_is_summed_up_on_one_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    services = FakeServices()

    exit_code = run_command(["--name", RUN_LABEL], services)

    assert exit_code == 0
    assert services.experiment_langfuse.experiment_calls[0].name == RUN_LABEL
    printed = capsys.readouterr().out
    assert f"2 ok, 0 failed · Langfuse experiment: https://lf/run · Run: {FULL_RUN_NAME}" in printed


def test_a_limit_is_passed_to_the_run_and_the_wait_is_only_for_that_many_briefs(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Langfuse holds one brief of the run: enough for a run of one brief, so nothing is waited for.
    services = FakeServices(review_page_langfuse=review_page_langfuse_with_briefs_received(1))

    exit_code = run_command(["--name", RUN_LABEL, "--limit", "1"], services)

    assert exit_code == 0
    assert services.experiment_langfuse.experiment_calls[0].dataset_item_ids == [
        "item-airplane-mode"
    ]
    assert services.clock.seconds_slept == []
    assert "Found 1 of 1 briefs" in capsys.readouterr().out


def test_a_missing_dataset_stops_the_run_at_step_2_before_any_model_call(
    capsys: pytest.CaptureFixture[str],
) -> None:
    services = FakeServices(experiment_langfuse=FakeExperimentLangfuse())

    exit_code = run_command(["--name", RUN_LABEL], services)

    assert exit_code == 2
    assert (
        "Stopped at step 2 of 3 (writing scripts): couldn't start: dataset scriptwriter/v2/dev "
        "not found in Langfuse"
    ) in capsys.readouterr().out
    assert services.llm_client.system_messages == []
    assert not PAGE_PATH.exists()


def test_without_a_dataset_the_scripts_are_written_on_v2_dev() -> None:
    services = FakeServices()

    assert run_command(["--name", RUN_LABEL], services) == 0
    assert services.experiment_langfuse.datasets_asked_for == ["scriptwriter/v2/dev"]


def test_dataset_stress_test_writes_the_scripts_and_builds_the_page_on_that_dataset(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Both the scriptwriter run and the review page's run lookup see only the stress dataset.
    stress_test_run = make_experiment(
        FULL_RUN_NAME,
        "2026-11-30T14:30:00Z",
        dataset_id=STRESS_TEST_DATASET_ID,
        metadata=RUN_METADATA,
    )
    review_page_langfuse = make_review_page_langfuse(
        [stress_test_run],
        [
            moved_into_run(weathernext_experiment_item(), stress_test_run),
            moved_into_run(el_nino_experiment_item(), stress_test_run),
        ],
    )
    review_page_langfuse.datasets_by_name.clear()
    add_stress_test_dataset(review_page_langfuse.datasets_by_name)
    services = FakeServices(
        experiment_langfuse=langfuse_with_dataset(two_briefs(), STRESS_TEST_DATASET_NAME),
        review_page_langfuse=review_page_langfuse,
    )

    exit_code = run_command(["--name", RUN_LABEL, "--dataset", "stress-test"], services)

    assert exit_code == 0
    assert services.experiment_langfuse.datasets_asked_for == ["scriptwriter/stress-test"]
    run_metadata = services.experiment_langfuse.experiment_calls[0].metadata
    assert run_metadata is not None
    assert run_metadata["dataset"] == "scriptwriter/stress-test"
    assert PAGE_PATH.is_file()
    assert f"Wrote {PAGE_PATH} · Found 2 of 2 briefs" in capsys.readouterr().out


# --- step 3: building the review page -----------------------------------------------------------


def test_the_page_is_built_for_the_full_run_name_not_a_newer_run_with_the_same_label(
    capsys: pytest.CaptureFixture[str],
) -> None:
    services = FakeServices()
    newer_run_with_the_same_label = make_experiment(
        f"{RUN_LABEL} - 2026-12-01T09:00:00.000000Z", "2026-12-01T09:00:00Z", metadata=RUN_METADATA
    )
    services.review_page_langfuse.api.experiments.experiments.append(newer_run_with_the_same_label)

    exit_code = run_command(["--name", RUN_LABEL], services)

    assert exit_code == 0
    # The newer run would be dated 2026-12-01 and has no briefs, so this page is the run's own.
    assert PAGE_PATH.is_file()
    page_html = PAGE_PATH.read_text(encoding="utf-8")
    assert FULL_RUN_NAME in page_html
    assert "2026-12-01T09:00:00" not in page_html
    printed = capsys.readouterr().out
    assert f"Wrote {PAGE_PATH} · Found 2 of 2 briefs" in printed
    assert "Warning" not in printed


def test_a_page_that_cannot_be_written_stops_at_step_3_with_exit_2(
    capsys: pytest.CaptureFixture[str],
) -> None:
    Path("reviews").write_text("a file where the reviews folder should be", encoding="utf-8")

    exit_code = run_command(["--name", RUN_LABEL], FakeServices())

    assert exit_code == 2
    assert (
        "Stopped at step 3 of 3 (building the review page): Langfuse or unexpected error"
        in capsys.readouterr().out
    )


def test_pending_traces_are_sent_before_waiting_for_langfuse_and_again_at_the_end() -> None:
    services = FakeServices(review_page_langfuse=review_page_langfuse_with_briefs_received(1))

    def receive_the_last_brief_and_record_the_sleep() -> None:
        services.record_sleep()
        receive_one_more_brief(services.review_page_langfuse)

    services.clock.on_each_sleep = receive_the_last_brief_and_record_the_sleep

    assert run_command(["--name", RUN_LABEL], services) == 0
    assert services.events == ["traces sent", "slept", "traces sent"]


def test_the_page_waits_until_langfuse_has_every_brief_of_the_run(
    capsys: pytest.CaptureFixture[str],
) -> None:
    services = FakeServices(review_page_langfuse=review_page_langfuse_with_briefs_received(0))

    def receive_one_more_brief_while_sleeping() -> None:
        receive_one_more_brief(services.review_page_langfuse)

    services.clock.on_each_sleep = receive_one_more_brief_while_sleeping

    exit_code = run_command(["--name", RUN_LABEL], services)

    assert exit_code == 0
    assert services.clock.seconds_slept == [5, 5]
    printed = capsys.readouterr().out
    assert "Waiting for Langfuse to receive all 2 briefs (found 0 so far)" in printed
    assert "Waiting for Langfuse to receive all 2 briefs (found 1 so far)" in printed
    assert "Found 2 of 2 briefs" in printed
    assert "Warning" not in printed


def test_a_run_langfuse_has_not_listed_yet_is_waited_for_too() -> None:
    services = FakeServices()
    experiments_api = services.review_page_langfuse.api.experiments
    listed_experiments = experiments_api.experiments
    experiments_api.experiments = []

    def list_the_run_while_sleeping() -> None:
        experiments_api.experiments = listed_experiments

    services.clock.on_each_sleep = list_the_run_while_sleeping

    assert run_command(["--name", RUN_LABEL], services) == 0
    assert services.clock.seconds_slept == [5]
    assert PAGE_PATH.is_file()


def test_after_90_seconds_the_page_is_built_with_the_briefs_found_and_a_warning(
    capsys: pytest.CaptureFixture[str],
) -> None:
    services = FakeServices(review_page_langfuse=review_page_langfuse_with_briefs_received(1))

    exit_code = run_command(["--name", RUN_LABEL], services)

    assert exit_code == 0
    assert sum(services.clock.seconds_slept) == 90
    assert PAGE_PATH.is_file()
    printed = capsys.readouterr().out
    assert "Found 1 of 2 briefs" in printed
    assert "Warning: after 90 s Langfuse had only 1 of the 2 briefs" in printed
    assert f"build_scriptwriter_review_page '{FULL_RUN_NAME}'" in printed


def test_a_run_langfuse_never_lists_stops_at_step_3(capsys: pytest.CaptureFixture[str]) -> None:
    services = FakeServices(review_page_langfuse=make_review_page_langfuse([], []))

    exit_code = run_command(["--name", RUN_LABEL], services)

    assert exit_code == 2
    assert (
        "Stopped at step 3 of 3 (building the review page): no scriptwriter run named "
        f"'{FULL_RUN_NAME}'"
    ) in capsys.readouterr().out
    assert not PAGE_PATH.exists()


# --- the log ------------------------------------------------------------------------------------


def test_the_log_shows_the_three_step_headers_in_order_with_times_and_the_total_time(
    capsys: pytest.CaptureFixture[str],
) -> None:
    services = FakeServices()

    assert run_command(["--name", RUN_LABEL], services) == 0

    lines = printed_lines(capsys)
    step_headers = [line for line in lines if "/3]" in line]
    assert step_headers == [
        "14:30:00  [1/3] Pushing the scriptwriter prompt …",
        "14:30:00  [2/3] Running the scriptwriter experiment …",
        "14:30:00  [3/3] Building the review page …",
    ]
    assert lines[-1] == "14:30:00  Done in 0s"


def test_step_2_sums_up_the_code_checks_under_the_run_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = run_command(["--name", RUN_LABEL], FakeServices())

    assert exit_code == 0
    printed = capsys.readouterr().out
    assert "Checks (2 scripts written, 0 without a script):" in printed
    for check_name in (
        "fact_tags_exist_in_brief",
        "length_within_60_to_120_seconds",
        "voiceover_fits_frame_duration",
        "on_screen_text_is_short",
    ):
        assert check_name in printed
    # The check lines come after the run's own summary line, inside step 2.
    assert printed.index("2 ok, 0 failed") < printed.index("Checks (") < printed.index("[3/3]")
