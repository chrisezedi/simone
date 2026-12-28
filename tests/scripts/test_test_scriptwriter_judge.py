"""The test_scriptwriter_judge command: check the judge prompts, run one test, print the report.

Every service is a fake (the prompt fake of ``prompt_sync``, the experiment fake of the
scriptwriter run, and a datasets and projects API), so nothing here touches the network or a
paid model.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import pytest
from langfuse.api import DatasetItem, NotFoundError, PaginatedDatasets
from langfuse.experiment import EvaluatorFunction, RunEvaluatorFunction, TaskFunction
from langfuse.model import ChatPromptClient, TextPromptClient
from pydantic import BaseModel

from agents.scriptwriter.script_judges import JudgeVerdict
from core.config import SCRIPT_JUDGE_PINS, ConfigError
from core.costs import add_cost
from core.db.briefs_repo import Pins
from core.llm.errors import LLMCallError, StepName
from scripts.test_scriptwriter_judge import JudgeTestConnections, main
from tests.scripts.test_build_scriptwriter_review_page import FakeProjectsApi
from tests.scriptwriter.test_judge_test_run import (
    FakeJudgeClient,
    make_set_dataset_item,
)
from tests.scriptwriter.test_run_on_dataset import (
    FakeDataset,
    FakeExperimentLangfuse,
    FakeFinishedLangfuseExperiment,
)
from tests.test_prompt_sync import FakeLangfuse as FakePromptLangfuse
from tests.test_prompt_sync import make_agent_folder, text_client, write

JUDGE = "hook_grabs_attention"
PROMPT_NAME = f"scriptwriter-judges/{JUDGE}"
PROMPT_TEXT = "You grade the hook."
SET_1 = f"scriptwriter/judges/{JUDGE}/set-1"
SET_2 = f"scriptwriter/judges/{JUDGE}/set-2"
SET_3 = f"scriptwriter/judges/{JUDGE}/set-3"
BASE_URL = "https://langfuse.example"
PROJECT_ID = "project-1"
SECRET_IN_ERROR = "secret response body sk-123"


def set_items(dataset_name: str) -> list[DatasetItem]:
    """Three scripts: two fails (owner, gemini) and a pass, all from the given set."""
    items = [
        make_set_dataset_item(
            "trace-a", key_grade="fail", key_reason="opens on a date", graded_by="owner"
        ),
        make_set_dataset_item("trace-b", key_grade="fail", graded_by="gemini"),
        make_set_dataset_item("trace-c", key_grade="pass", graded_by="gemini"),
    ]
    return [item.model_copy(update={"dataset_name": dataset_name}) for item in items]


@dataclass
class FakeDatasetsListApi:
    """Lists dataset names two to a page, as Langfuse pages its list."""

    names: list[str]
    page_size: int = 2

    def list(self, *, page: int | None = None, limit: int | None = None) -> PaginatedDatasets:
        page_number = page or 1
        start = (page_number - 1) * self.page_size
        names_on_page = self.names[start : start + self.page_size]
        total_pages = max(1, -(-len(self.names) // self.page_size))
        return PaginatedDatasets.model_validate(
            {
                "data": [
                    {
                        "id": name,
                        "name": name,
                        "metadata": None,
                        "project_id": PROJECT_ID,
                        "created_at": "2026-12-02T12:00:00Z",
                        "updated_at": "2026-12-02T12:00:00Z",
                    }
                    for name in names_on_page
                ],
                "meta": {
                    "page": page_number,
                    "limit": self.page_size,
                    "total_items": len(self.names),
                    "total_pages": total_pages,
                },
            }
        )


@dataclass
class FakeJudgeTestApi:
    datasets: FakeDatasetsListApi
    projects: FakeProjectsApi


@dataclass
class FakeJudgeTestLangfuse:
    """The one Langfuse client: prompts (with older versions kept), datasets and experiments."""

    prompts: FakePromptLangfuse
    experiments: FakeExperimentLangfuse
    api: FakeJudgeTestApi
    earlier_prompt_texts: dict[tuple[str, int], str] = field(default_factory=dict)
    prompt_versions_asked_for: list[int | None] = field(default_factory=list)
    # Which experiment (1 for the first) raises instead of running; None: every one runs.
    experiment_number_that_raises: int | None = None
    experiments_started: int = 0

    def get_prompt(
        self,
        name: str,
        *,
        version: int | None = None,
        label: str | None = None,
        type: Literal["text"] = "text",
        cache_ttl_seconds: int | None = None,
    ) -> TextPromptClient | ChatPromptClient:
        self.prompt_versions_asked_for.append(version)
        if version is None:
            return self.prompts.get_prompt(
                name, label=label, type=type, cache_ttl_seconds=cache_ttl_seconds
            )
        if name in self.prompts.live and self.prompts.live[name][0] == version:
            return text_client(name, version, self.prompts.live[name][1])
        if (name, version) in self.earlier_prompt_texts:
            return text_client(name, version, self.earlier_prompt_texts[(name, version)])
        raise NotFoundError(body=SECRET_IN_ERROR)

    def create_prompt(
        self,
        *,
        name: str,
        prompt: str,
        labels: list[str],
        type: Literal["text"],
        commit_message: str | None,
    ) -> TextPromptClient:
        return self.prompts.create_prompt(
            name=name, prompt=prompt, labels=labels, type=type, commit_message=commit_message
        )

    def get_dataset(self, name: str) -> FakeDataset:
        return self.experiments.get_dataset(name)

    def run_experiment(
        self,
        *,
        name: str,
        description: str | None,
        data: list[DatasetItem],
        task: TaskFunction,
        evaluators: list[EvaluatorFunction],
        run_evaluators: list[RunEvaluatorFunction],
        max_concurrency: int,
        metadata: dict[str, str] | None,
    ) -> FakeFinishedLangfuseExperiment:
        self.experiments_started += 1
        if self.experiments_started == self.experiment_number_that_raises:
            raise RuntimeError(SECRET_IN_ERROR)
        return self.experiments.run_experiment(
            name=name,
            description=description,
            data=data,
            task=task,
            evaluators=evaluators,
            run_evaluators=run_evaluators,
            max_concurrency=max_concurrency,
            metadata=metadata,
        )

    def update_current_span(self, *, metadata: dict[str, float | None]) -> None:
        self.experiments.update_current_span(metadata=metadata)


def judge_says(verdict: Literal["pass", "fail"]) -> FakeJudgeClient:
    return FakeJudgeClient(
        verdict=JudgeVerdict(
            verdict=verdict,
            failed_condition=1 if verdict == "fail" else None,
            reason=f"the judge says {verdict}",
            ending_starts_at=None,
        )
    )


FINAL_CHECK_FAIL_TRACE_IDS = ["fail-1", "fail-2", "fail-3", "fail-4", "fail-5"]
FINAL_CHECK_PASS_TRACE_IDS = ["pass-1", "pass-2"]


def final_check_set_items() -> list[DatasetItem]:
    """Set 3: five fails and two passes, enough fails for the judge to be trusted."""
    items = [
        make_set_dataset_item(trace_id, key_grade="fail") for trace_id in FINAL_CHECK_FAIL_TRACE_IDS
    ] + [
        make_set_dataset_item(trace_id, key_grade="pass") for trace_id in FINAL_CHECK_PASS_TRACE_IDS
    ]
    return [item.model_copy(update={"dataset_name": SET_3}) for item in items]


class JudgeClientWithVerdictsPerRun:
    """Answers each script with its own verdicts, one per run in run order; a script not listed
    gets the answer key's grade every run. A script's set input names its trace ID."""

    def __init__(self, verdicts_by_trace_id: dict[str, list[Literal["pass", "fail"]]]) -> None:
        self.verdicts_by_trace_id = verdicts_by_trace_id
        self.calls_by_trace_id: dict[str, int] = {}
        self.cost_per_call_usd: float | None = None
        self.calls: list[tuple[StepName, str, str]] = []

    def structured[T: BaseModel](
        self, step: StepName, *, system: str, user: str, schema: type[T]
    ) -> T:
        self.calls.append((step, system, user))
        add_cost("llm", self.cost_per_call_usd)
        trace_id = user.split("Scene: ", 1)[1]
        run_index = self.calls_by_trace_id.get(trace_id, 0)
        self.calls_by_trace_id[trace_id] = run_index + 1
        default_verdict: Literal["pass", "fail"] = (
            "fail" if trace_id in FINAL_CHECK_FAIL_TRACE_IDS else "pass"
        )
        verdicts = self.verdicts_by_trace_id.get(trace_id, [default_verdict] * 5)
        verdict = verdicts[run_index]
        judge_verdict = JudgeVerdict(
            verdict=verdict,
            failed_condition=1 if verdict == "fail" else None,
            reason=f"the judge says {verdict}",
            ending_starts_at=None,
        )
        return schema.model_validate(judge_verdict.model_dump())


@dataclass
class FakeServices:
    langfuse: FakeJudgeTestLangfuse = field(
        default_factory=lambda: FakeJudgeTestLangfuse(
            prompts=FakePromptLangfuse(live={PROMPT_NAME: (3, PROMPT_TEXT)}),
            experiments=FakeExperimentLangfuse(
                datasets={
                    SET_1: FakeDataset(items=set_items(SET_1)),
                    SET_2: FakeDataset(items=set_items(SET_2)),
                }
            ),
            api=FakeJudgeTestApi(
                datasets=FakeDatasetsListApi(names=["scriptwriter/v2/dev", SET_1, SET_2]),
                projects=FakeProjectsApi(project_ids=[PROJECT_ID]),
            ),
        )
    )
    llm_client: FakeJudgeClient | JudgeClientWithVerdictsPerRun = field(
        default_factory=lambda: judge_says("fail")
    )
    pins_connected_with: list[Pins] = field(default_factory=list)
    traces_sent: int = 0
    use_local_prompts: bool = False

    def connect(self, judge_pins: Pins) -> JudgeTestConnections:
        self.pins_connected_with.append(judge_pins)
        return JudgeTestConnections(
            llm_client=self.llm_client,
            langfuse_client=self.langfuse,
            langfuse_base_url=BASE_URL,
            send_pending_traces_to_langfuse=self.record_traces_sent,
            use_local_prompts=self.use_local_prompts,
        )

    def record_traces_sent(self) -> None:
        self.traces_sent += 1


@pytest.fixture(autouse=True)
def prompts_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A prompts folder with Simone's, the scriptwriter's and the judges' prompts."""
    prompts_folder = tmp_path / "prompts"
    prompts_folder.mkdir()
    write(prompts_folder, {"extract.md": "You extract facts."})
    write(make_agent_folder(prompts_folder, "scriptwriter"), {"write_script.md": "Write."})
    write(make_agent_folder(prompts_folder, "scriptwriter-judges"), {f"{JUDGE}.md": PROMPT_TEXT})
    monkeypatch.setattr("scripts.test_scriptwriter_judge.PROMPTS_FOLDER", prompts_folder)
    return prompts_folder


def run_command(arguments: list[str], services: FakeServices) -> int:
    return main(arguments, connect=services.connect, describe_git_commit=lambda: "abc1234")


def never_connected(judge_pins: Pins) -> JudgeTestConnections:
    raise AssertionError("bad arguments must not connect to anything")


# --- arguments ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["--judge", "made_up_judge"],
        ["--judge", JUDGE, "--set", "0"],
        ["--judge", JUDGE, "--set", "two"],
        ["--judge", JUDGE, "--prompt-version", "0"],
        ["--judge", JUDGE, "--name", "   "],
    ],
)
def test_bad_arguments_exit_1_without_connecting(arguments: list[str]) -> None:
    assert main(arguments, connect=never_connected) == 1


def test_help_exits_0() -> None:
    assert main(["--help"], connect=never_connected) == 0


# --- startup ------------------------------------------------------------------------------------


def test_a_full_run_runs_the_newest_set_and_prints_the_report(
    capsys: pytest.CaptureFixture[str],
) -> None:
    services = FakeServices()
    assert run_command(["--judge", JUDGE, "--name", "hook-judge-v1"], services) == 0
    output = capsys.readouterr().out
    assert services.langfuse.prompts.created == []
    calls = services.langfuse.experiments.experiment_calls
    assert len(calls) == 1
    assert calls[0].name == "hook-judge-v1"
    assert calls[0].dataset_item_ids == [item.id for item in set_items(SET_2)]
    assert calls[0].metadata == {
        "judge": JUDGE,
        "prompt": f"{PROMPT_NAME} v3",
        "prompt_version": "3",
        "model": "anthropic/claude-sonnet-5.5",
        "provider": "anthropic",
        "set": SET_2,
    }
    assert services.llm_client.calls[0][1] == PROMPT_TEXT
    assert (
        "Judge: hook_grabs_attention · prompt v3 · anthropic/claude-sonnet-5.5 · test set 2"
        in output
    )
    assert "Improving run: one run" in output
    assert f"{BASE_URL}/project/{PROJECT_ID}/traces/trace-c" in output
    assert services.traces_sent == 1


def test_a_prompt_that_differs_stops_the_test_and_is_not_uploaded(
    capsys: pytest.CaptureFixture[str],
) -> None:
    services = FakeServices()
    services.langfuse.prompts.live = {PROMPT_NAME: (2, "an older prompt")}
    assert run_command(["--judge", JUDGE], services) == 2
    output = capsys.readouterr().out
    assert "Couldn't start: prompt files differ from Langfuse production" in output
    assert PROMPT_NAME in output and "SIMONE_USE_LOCAL_PROMPTS=true" in output
    assert services.langfuse.prompts.created == []
    assert services.llm_client.calls == []


def test_with_local_prompts_the_edited_file_is_tested_and_the_run_says_so(
    prompts_folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (prompts_folder / "scriptwriter-judges" / f"{JUDGE}.md").write_text("Edited on a branch.")
    services = FakeServices(use_local_prompts=True)
    assert run_command(["--judge", JUDGE], services) == 0
    assert "Running on the local prompt files (commit abc1234)." in capsys.readouterr().out
    assert services.llm_client.calls[0][1] == "Edited on a branch."
    metadata = services.langfuse.experiments.experiment_calls[0].metadata
    assert metadata is not None
    assert (metadata["prompt_source"], metadata["git_commit"]) == ("local files", "abc1234")
    assert metadata["prompt_fingerprint"] and metadata["prompt_version"] == "0"
    assert services.langfuse.prompt_versions_asked_for == []
    assert services.langfuse.prompts.created == []


@pytest.mark.parametrize(
    ("options", "refusal"),
    [
        (["--final"], "--final can't be used with local prompts"),
        (["--prompt-version", "1"], "--prompt-version can't be used with local prompts"),
    ],
)
def test_local_prompts_can_never_lock_a_judge_or_pick_a_version(
    options: list[str], refusal: str, capsys: pytest.CaptureFixture[str]
) -> None:
    services = FakeServices(use_local_prompts=True)
    assert run_command(["--judge", JUDGE, *options], services) == 2
    assert f"Couldn't start: {refusal}" in capsys.readouterr().out
    assert services.llm_client.calls == []
    assert services.langfuse.experiments.experiment_calls == []


def test_the_scores_are_written_on_items_and_run() -> None:
    services = FakeServices()
    run_command(["--judge", JUDGE], services)
    experiments = services.langfuse.experiments
    first_item_scores = experiments.item_scores_by_dataset_item_id[set_items(SET_2)[0].id]
    assert [(e.name, e.value) for e in first_item_scores] == [
        ("verdict", "fail"),
        ("agreement", "agree"),
    ]
    assert {e.name: e.value for e in experiments.run_scores} == {
        "fails_caught": 1.0,
        "passes_kept": 0.0,
    }


def test_set_and_prompt_version_can_be_chosen() -> None:
    services = FakeServices()
    services.langfuse.earlier_prompt_texts[(PROMPT_NAME, 1)] = "the first prompt"
    assert run_command(["--judge", JUDGE, "--set", "1", "--prompt-version", "1"], services) == 0
    call = services.langfuse.experiments.experiment_calls[0]
    assert call.dataset_item_ids == [item.id for item in set_items(SET_1)]
    assert call.metadata is not None and call.metadata["prompt_version"] == "1"
    assert services.llm_client.calls[0][1] == "the first prompt"


def test_model_overrides_only_the_chosen_judges_pin() -> None:
    services = FakeServices()
    run_command(["--judge", JUDGE, "--model", "openai/gpt-6.2-sol"], services)
    pins = services.pins_connected_with[0]
    assert pins.steps["judge_hook_grabs_attention"].model == "openai/gpt-6.2-sol"
    assert pins.steps["judge_hook_grabs_attention"].provider == "openai"
    assert (
        pins.steps["judge_easy_to_understand"]
        == SCRIPT_JUDGE_PINS.steps["judge_easy_to_understand"]
    )
    call = services.langfuse.experiments.experiment_calls[0]
    assert call.metadata is not None and call.metadata["model"] == "openai/gpt-6.2-sol"


def test_without_model_the_pins_are_the_config_pins() -> None:
    services = FakeServices()
    run_command(["--judge", JUDGE], services)
    assert services.pins_connected_with == [SCRIPT_JUDGE_PINS]


def test_a_missing_prompt_version_exits_2_before_any_judge_call(
    capsys: pytest.CaptureFixture[str],
) -> None:
    services = FakeServices()
    assert run_command(["--judge", JUDGE, "--prompt-version", "9"], services) == 2
    output = capsys.readouterr().out
    assert "Couldn't start" in output and PROMPT_NAME in output
    assert SECRET_IN_ERROR not in output
    assert services.llm_client.calls == []
    assert services.langfuse.experiments.experiment_calls == []


def test_a_missing_set_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    services = FakeServices()
    assert run_command(["--judge", JUDGE, "--set", "7"], services) == 2
    output = capsys.readouterr().out
    assert "Couldn't start" in output and f"{JUDGE}/set-7" in output
    assert services.langfuse.experiments.experiment_calls == []


def test_no_set_at_all_exits_2_naming_the_build_command(capsys: pytest.CaptureFixture[str]) -> None:
    services = FakeServices()
    services.langfuse.api.datasets.names = ["scriptwriter/v2/dev"]
    assert run_command(["--judge", JUDGE], services) == 2
    assert "build_scriptwriter_judge_test_set" in capsys.readouterr().out


def test_an_empty_set_exits_2() -> None:
    services = FakeServices()
    services.langfuse.experiments.datasets[SET_2] = FakeDataset(items=[])
    assert run_command(["--judge", JUDGE], services) == 2
    assert services.langfuse.experiments.experiment_calls == []


def test_the_highest_set_number_wins_across_pages() -> None:
    services = FakeServices()
    set_10 = f"scriptwriter/judges/{JUDGE}/set-10"
    services.langfuse.api.datasets.names = [set_10, SET_1, "scriptwriter/v2/dev", SET_2]
    services.langfuse.experiments.datasets[set_10] = FakeDataset(items=set_items(set_10))
    assert run_command(["--judge", JUDGE], services) == 0
    call = services.langfuse.experiments.experiment_calls[0]
    assert call.metadata is not None and call.metadata["set"] == set_10


def test_missing_settings_exit_2(capsys: pytest.CaptureFixture[str]) -> None:
    def connect_without_settings(judge_pins: Pins) -> JudgeTestConnections:
        raise ConfigError("LANGFUSE_BASE_URL is not set")

    assert main(["--judge", JUDGE], connect=connect_without_settings) == 2
    assert "LANGFUSE_BASE_URL is not set" in capsys.readouterr().out


def test_a_failed_prompt_comparison_exits_2_without_leaking_error_text(
    capsys: pytest.CaptureFixture[str],
) -> None:
    services = FakeServices()
    services.langfuse.prompts.get_error = RuntimeError(SECRET_IN_ERROR)
    assert run_command(["--judge", JUDGE], services) == 2
    output = capsys.readouterr().out
    assert "RuntimeError" in output and SECRET_IN_ERROR not in output
    assert services.langfuse.experiments.experiment_calls == []


def test_an_unexpected_connect_error_exits_2_without_its_text(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def broken_connect(judge_pins: Pins) -> JudgeTestConnections:
        raise RuntimeError(SECRET_IN_ERROR)

    assert main(["--judge", JUDGE], connect=broken_connect) == 2
    output = capsys.readouterr().out
    assert "RuntimeError" in output and SECRET_IN_ERROR not in output


# --- the run ------------------------------------------------------------------------------------


def test_a_judge_error_is_couldnt_judge_and_the_run_still_exits_0(
    capsys: pytest.CaptureFixture[str],
) -> None:
    services = FakeServices()
    services.llm_client = FakeJudgeClient(
        error=LLMCallError("judge_hook_grabs_attention", "timeout", SECRET_IN_ERROR)
    )
    assert run_command(["--judge", JUDGE], services) == 0
    output = capsys.readouterr().out
    assert "Couldn't judge: 3 scripts (left out of both rates)" in output
    assert SECRET_IN_ERROR not in output


def test_the_judges_cost_reaches_the_report(capsys: pytest.CaptureFixture[str]) -> None:
    services = FakeServices()
    services.llm_client.cost_per_call_usd = 0.01
    assert run_command(["--judge", JUDGE], services) == 0
    assert "Judges' cost: $0.0300" in capsys.readouterr().out


# --- the final check (--final) ------------------------------------------------------------------


def final_check_services(
    verdicts_by_trace_id: dict[str, list[Literal["pass", "fail"]]] | None = None,
) -> FakeServices:
    services = FakeServices()
    services.langfuse.experiments.datasets[SET_3] = FakeDataset(items=final_check_set_items())
    services.langfuse.api.datasets.names.append(SET_3)
    services.llm_client = JudgeClientWithVerdictsPerRun(verdicts_by_trace_id or {})
    return services


def test_final_runs_five_experiments_with_final_names_and_metadata(
    capsys: pytest.CaptureFixture[str],
) -> None:
    services = final_check_services()
    run_command(["--judge", JUDGE, "--name", "hook-judge-v3", "--final"], services)
    calls = services.langfuse.experiments.experiment_calls
    assert [call.name for call in calls] == [
        f"hook-judge-v3 final {run_number} of 5" for run_number in range(1, 6)
    ]
    for run_number, call in enumerate(calls, start=1):
        assert call.dataset_item_ids == [item.id for item in final_check_set_items()]
        assert call.metadata == {
            "judge": JUDGE,
            "prompt": f"{PROMPT_NAME} v3",
            "prompt_version": "3",
            "model": "anthropic/claude-sonnet-5.5",
            "provider": "anthropic",
            "set": SET_3,
            "final_check": "hook-judge-v3",
            "final_check_run": f"{run_number} of 5",
        }
        assert call.description is not None and f"run {run_number} of 5" in call.description
        assert call.evaluator_names == ["evaluate_verdict_and_agreement"]
        assert call.run_evaluator_names == ["evaluate_fails_caught_and_passes_kept"]


def test_final_starts_up_once_before_the_runs(capsys: pytest.CaptureFixture[str]) -> None:
    improving_services = final_check_services()
    run_command(["--judge", JUDGE], improving_services)
    services = final_check_services()
    run_command(["--judge", JUDGE, "--final"], services)
    assert services.langfuse.prompts.created == []
    # The prompt check and fetch ask Langfuse exactly as often as one improving run does.
    assert (
        services.langfuse.prompt_versions_asked_for
        == improving_services.langfuse.prompt_versions_asked_for
    )
    assert services.langfuse.experiments.datasets_asked_for == [SET_3]
    assert services.pins_connected_with == [SCRIPT_JUDGE_PINS]
    assert services.traces_sent == 1


def test_a_trusted_final_check_exits_0_and_prints_the_lock_entry(
    capsys: pytest.CaptureFixture[str],
) -> None:
    services = final_check_services()
    services.llm_client.cost_per_call_usd = 0.01
    assert run_command(["--judge", JUDGE, "--name", "hook-judge-v3", "--final"], services) == 0
    output = capsys.readouterr().out
    for run_number in range(1, 6):
        assert f"Run {run_number} of 5 done" in output
    assert "Final check: 5 runs" in output
    assert "Trusted." in output
    assert '"hook_grabs_attention": LockedScriptJudge(' in output
    assert 'reasoning_effort="medium"' in output
    assert "test_set=3, fails_in_test_set=5," in output
    assert "Judges' cost (5 runs): $0.3500" in output
    assert "Run 1 of 5: https://lf/run" in output
    # Only the final report: no improving report for each run.
    assert "Improving run" not in output


def test_a_final_check_with_too_many_flips_exits_3(capsys: pytest.CaptureFixture[str]) -> None:
    services = final_check_services({"fail-1": ["fail", "pass", "fail", "fail", "pass"]})
    assert run_command(["--judge", JUDGE, "--final"], services) == 3
    output = capsys.readouterr().out
    assert 'Not trusted: misses "flip rate".' in output
    assert "fail  pass  fail  fail  pass" in output
    assert "LockedScriptJudge(" not in output


def test_a_final_check_trusted_only_on_few_fails_exits_3(
    capsys: pytest.CaptureFixture[str],
) -> None:
    services = FakeServices()
    services.llm_client = JudgeClientWithVerdictsPerRun(
        {"trace-a": ["fail"] * 5, "trace-b": ["fail"] * 5, "trace-c": ["pass"] * 5}
    )
    assert run_command(["--judge", JUDGE, "--final"], services) == 3
    output = capsys.readouterr().out
    assert "Trusted on few fails (2)" in output
    assert '"hook_grabs_attention": LockedScriptJudge(' in output


def test_a_final_check_that_stops_on_run_3_exits_2_with_no_verdict(
    capsys: pytest.CaptureFixture[str],
) -> None:
    services = final_check_services()
    services.langfuse.experiment_number_that_raises = 3
    assert run_command(["--judge", JUDGE, "--final"], services) == 2
    output = capsys.readouterr().out
    assert "2 of 5 runs finished" in output
    assert "RuntimeError" in output
    assert SECRET_IN_ERROR not in output
    assert "Trusted" not in output and "Not trusted" not in output
    assert services.traces_sent == 1


def test_final_uses_the_model_override_in_the_lock_entry(
    capsys: pytest.CaptureFixture[str],
) -> None:
    services = final_check_services()
    assert (
        run_command(["--judge", JUDGE, "--model", "openai/gpt-6.2-sol", "--final"], services) == 0
    )
    assert 'model="openai/gpt-6.2-sol"' in capsys.readouterr().out
