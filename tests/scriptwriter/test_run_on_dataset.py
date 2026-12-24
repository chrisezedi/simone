"""Running the scriptwriter over the dataset as one Langfuse experiment, against fakes.

The fake Langfuse client runs each dataset item's task the way the SDK does (concurrently, on
one event loop, with a "current span" per dataset item), so the real ``asyncio.to_thread`` and
``metered()`` code paths are exercised. Nothing here touches the network or a paid model.
"""

import asyncio
import json
from contextvars import ContextVar
from dataclasses import dataclass, field

import pytest
from langfuse import Evaluation
from langfuse.api import DatasetItem, NotFoundError
from langfuse.experiment import (
    EvaluatorFunction,
    ExperimentItem,
    ExperimentItemResult,
    RunEvaluatorFunction,
    TaskFunction,
)
from pydantic import BaseModel, JsonValue

from agents.scriptwriter import code_check_evaluators
from agents.scriptwriter.code_checks import CODE_CHECK_NAMES
from agents.scriptwriter.run_on_dataset import (
    BriefOutcome,
    ScriptwriterRunSummary,
    build_write_script_task,
    run_scriptwriter_on_dataset,
)
from agents.scriptwriter.storyboard_markdown import build_storyboard_markdown
from core.costs import add_cost
from core.llm.errors import LLMCallError, StepName
from core.prompt_store import PromptUnavailableError
from tests.scriptwriter.small_script_prompts import SCRIPT_PROMPT_PARTS
from tests.scriptwriter.test_brief_to_model_input import airplane_mode_brief, weathernext_brief
from tests.scriptwriter.test_write_script import make_script

AIRPLANE_MODE_TOPIC = "What happens to your phone when you turn on airplane mode?"
WEATHERNEXT_TOPIC = "What does Google's new WeatherNext 3 weather dataset release change?"
DATASET_NAME = "scriptwriter/v2/dev"
STRESS_TEST_DATASET_NAME = "scriptwriter/stress-test"

# Set by the fake experiment client around each task call, as the SDK's dataset item span would be.
CURRENT_DATASET_ITEM_ID: ContextVar[str | None] = ContextVar(
    "current_dataset_item_id", default=None
)


# --- fakes --------------------------------------------------------------------------------------


def make_dataset_item(unvalidated_brief: object, dataset_item_id: str) -> DatasetItem:
    return DatasetItem.model_validate(
        {
            "id": dataset_item_id,
            "status": "ACTIVE",
            "input": unvalidated_brief,
            "expected_output": None,
            "metadata": None,
            "dataset_id": "scriptwriter-dataset",
            "dataset_name": DATASET_NAME,
            "created_at": "2026-11-30T12:00:00Z",
            "updated_at": "2026-11-30T12:00:00Z",
            "media_references": [],
        }
    )


def two_briefs() -> list[DatasetItem]:
    return [
        make_dataset_item(airplane_mode_brief(), "item-airplane-mode"),
        make_dataset_item(weathernext_brief(), "item-weathernext"),
    ]


@dataclass
class FakeLLMClient:
    """Writes the same script for every brief, except the topics it is told to fail on.

    Each call adds its brief's cost to the current cost meter, as the real LLM client does.
    """

    failures_by_topic: dict[str, Exception] = field(default_factory=dict)
    cost_by_topic: dict[str, float] = field(default_factory=dict)
    system_messages: list[str] = field(default_factory=list)

    def structured[T: BaseModel](
        self, step: StepName, *, system: str, user: str, schema: type[T]
    ) -> T:
        self.system_messages.append(system)
        for topic, cost_usd in self.cost_by_topic.items():
            if topic in user:
                add_cost("llm", cost_usd)
        for topic, failure in self.failures_by_topic.items():
            if topic in user:
                raise failure
        return schema.model_validate(make_script().model_dump())


@dataclass
class FakeFinishedLangfuseExperiment:
    run_name: str
    experiment_url: str | None
    item_results: list[ExperimentItemResult]


@dataclass
class FakeDataset:
    items: list[DatasetItem]


@dataclass(frozen=True)
class ExperimentCall:
    name: str
    description: str | None
    dataset_item_ids: list[str]
    max_concurrency: int
    metadata: dict[str, str] | None
    evaluator_names: list[str]
    run_evaluator_names: list[str]


@dataclass
class FakeExperimentLangfuse:
    """Hands out datasets and runs experiments the way the Langfuse SDK does, without a network."""

    datasets: dict[str, FakeDataset] = field(default_factory=dict)
    dataset_error: Exception | None = None
    # The SDK skips a dataset item before its task runs when, for example, its input is empty.
    dataset_item_ids_skipped_before_the_task: set[str] = field(default_factory=set)
    datasets_asked_for: list[str] = field(default_factory=list)
    experiment_calls: list[ExperimentCall] = field(default_factory=list)
    outputs_by_dataset_item_id: dict[str, object] = field(default_factory=dict)
    span_metadata_by_dataset_item_id: dict[str, object] = field(default_factory=dict)
    # The scores Langfuse would save: on each dataset item's trace, and on the run.
    item_scores_by_dataset_item_id: dict[str, list[Evaluation]] = field(default_factory=dict)
    run_scores: list[Evaluation] = field(default_factory=list)

    def get_dataset(self, name: str) -> FakeDataset:
        self.datasets_asked_for.append(name)
        if self.dataset_error is not None:
            raise self.dataset_error
        if name not in self.datasets:
            raise NotFoundError(body="not found")
        return self.datasets[name]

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
        self.experiment_calls.append(
            ExperimentCall(
                name,
                description,
                [dataset_item.id for dataset_item in data],
                max_concurrency,
                metadata,
                [function_name(evaluator) for evaluator in evaluators],
                [function_name(run_evaluator) for run_evaluator in run_evaluators],
            )
        )
        item_results = asyncio.run(
            self.run_every_dataset_item(data, task, evaluators, max_concurrency)
        )
        # Like the SDK: a run evaluator that raises is logged and skipped.
        for run_evaluator in run_evaluators:
            try:
                run_evaluator_result = run_evaluator(item_results=item_results)
            except Exception:
                continue
            assert isinstance(run_evaluator_result, list), "our run evaluator returns a list"
            self.run_scores.extend(run_evaluator_result)
        return FakeFinishedLangfuseExperiment(
            run_name=f"{name} - 2026-11-30T14:30:00.000000Z",
            experiment_url="https://lf/run",
            item_results=item_results,
        )

    async def run_every_dataset_item(
        self,
        data: list[DatasetItem],
        task: TaskFunction,
        evaluators: list[EvaluatorFunction],
        max_concurrency: int,
    ) -> list[ExperimentItemResult]:
        concurrency_limit = asyncio.Semaphore(max_concurrency)
        item_results = await asyncio.gather(
            *(
                self.run_one_dataset_item(dataset_item, task, evaluators, concurrency_limit)
                for dataset_item in data
            )
        )
        return [item_result for item_result in item_results if item_result is not None]

    async def run_one_dataset_item(
        self,
        dataset_item: DatasetItem,
        task: TaskFunction,
        evaluators: list[EvaluatorFunction],
        concurrency_limit: asyncio.Semaphore,
    ) -> ExperimentItemResult | None:
        if dataset_item.id in self.dataset_item_ids_skipped_before_the_task:
            return None
        async with concurrency_limit:
            CURRENT_DATASET_ITEM_ID.set(dataset_item.id)
            experiment_item: ExperimentItem = dataset_item
            task_output: object = task(item=experiment_item)
            if asyncio.iscoroutine(task_output):
                task_output = await task_output
            self.outputs_by_dataset_item_id[dataset_item.id] = task_output
        evaluations = self.run_evaluators_like_the_sdk(dataset_item, task_output, evaluators)
        self.item_scores_by_dataset_item_id[dataset_item.id] = evaluations
        return ExperimentItemResult(
            item=dataset_item, output=task_output, evaluations=evaluations, trace_id=None
        )

    def run_evaluators_like_the_sdk(
        self, dataset_item: DatasetItem, task_output: object, evaluators: list[EvaluatorFunction]
    ) -> list[Evaluation]:
        """Call each evaluator with the SDK's keyword arguments. Like the SDK, an evaluator
        that raises loses all of its own results, and the others still run."""
        evaluations: list[Evaluation] = []
        for evaluator in evaluators:
            try:
                evaluator_result = evaluator(
                    input=dataset_item.input,
                    output=task_output,
                    expected_output=dataset_item.expected_output,
                    metadata=dataset_item.metadata,
                )
            except Exception:
                continue
            assert isinstance(evaluator_result, list), "our evaluators return lists"
            evaluations.extend(evaluator_result)
        return evaluations

    def update_current_span(self, *, metadata: dict[str, float | None]) -> None:
        current_dataset_item_id = CURRENT_DATASET_ITEM_ID.get()
        assert current_dataset_item_id is not None, "only called inside a dataset item's task"
        self.span_metadata_by_dataset_item_id[current_dataset_item_id] = metadata


def function_name(function: object) -> str:
    name = getattr(function, "__name__", None)
    assert isinstance(name, str)
    return name


def langfuse_with_dataset(
    dataset_items: list[DatasetItem], dataset_name: str = DATASET_NAME
) -> FakeExperimentLangfuse:
    return FakeExperimentLangfuse(datasets={dataset_name: FakeDataset(items=dataset_items)})


@dataclass
class FinishedBriefs:
    outcomes: list[BriefOutcome] = field(default_factory=list)

    def record(self, brief_outcome: BriefOutcome) -> None:
        self.outcomes.append(brief_outcome)


def run_on(
    dataset_items: list[DatasetItem],
    llm_client: FakeLLMClient,
    langfuse_client: FakeExperimentLangfuse,
    finished_briefs: FinishedBriefs | None = None,
) -> None:
    if finished_briefs is None:
        finished_briefs = FinishedBriefs()
    run_scriptwriter_on_dataset(
        run_name="baseline",
        dataset_name=DATASET_NAME,
        dataset_items_to_run=dataset_items,
        dataset_brief_count=len(dataset_items),
        langfuse_client=langfuse_client,
        llm_client=llm_client,
        prompt_parts=SCRIPT_PROMPT_PARTS,
        on_brief_finished=finished_briefs.record,
    )


def read_output(
    langfuse_client: FakeExperimentLangfuse, dataset_item_id: str
) -> dict[str, JsonValue]:
    output_for_langfuse = langfuse_client.outputs_by_dataset_item_id[dataset_item_id]
    assert isinstance(output_for_langfuse, dict)
    return output_for_langfuse


# --- the run ------------------------------------------------------------------------------------


def test_every_brief_gets_an_ok_output_with_its_script_and_storyboard_markdown() -> None:
    langfuse_client = langfuse_with_dataset(two_briefs())

    run_on(two_briefs(), FakeLLMClient(), langfuse_client)

    for dataset_item_id in ("item-airplane-mode", "item-weathernext"):
        assert read_output(langfuse_client, dataset_item_id) == {
            "status": "ok",
            "script": make_script().model_dump(mode="json"),
            "storyboard_markdown": build_storyboard_markdown(make_script()),
        }


def test_a_model_failure_becomes_that_briefs_error_output_while_the_others_finish() -> None:
    llm_client = FakeLLMClient(
        failures_by_topic={AIRPLANE_MODE_TOPIC: LLMCallError("write_script", "http", "down", 503)}
    )
    langfuse_client = langfuse_with_dataset(two_briefs())

    run_on(two_briefs(), llm_client, langfuse_client)

    assert read_output(langfuse_client, "item-airplane-mode") == {
        "status": "error",
        "error_detail": "openrouter:write_script: http (503)",
    }
    assert read_output(langfuse_client, "item-weathernext")["status"] == "ok"


def test_a_prompt_failure_inside_a_brief_uses_its_own_error_detail() -> None:
    llm_client = FakeLLMClient(
        failures_by_topic={WEATHERNEXT_TOPIC: PromptUnavailableError("scriptwriter/x", "boom")}
    )
    langfuse_client = langfuse_with_dataset(two_briefs())

    run_on(two_briefs(), llm_client, langfuse_client)

    assert read_output(langfuse_client, "item-weathernext")["error_detail"] == (
        "prompts: could not fetch scriptwriter/x from Langfuse (boom)"
    )


def test_an_invalid_brief_becomes_its_error_output_while_the_others_finish() -> None:
    dataset_items = [
        make_dataset_item({"topic": "A brief with nothing else"}, "item-broken"),
        make_dataset_item(weathernext_brief(), "item-weathernext"),
    ]
    langfuse_client = langfuse_with_dataset(dataset_items)

    run_on(dataset_items, FakeLLMClient(), langfuse_client)

    broken_output = read_output(langfuse_client, "item-broken")
    assert broken_output["status"] == "error"
    assert isinstance(broken_output["error_detail"], str)
    assert broken_output["error_detail"].startswith("InvalidBriefError: not a valid brief")
    assert read_output(langfuse_client, "item-weathernext")["status"] == "ok"


def test_any_other_error_is_named_by_its_type_and_cut_to_500_characters() -> None:
    llm_client = FakeLLMClient(failures_by_topic={AIRPLANE_MODE_TOPIC: RuntimeError("x" * 2000)})
    langfuse_client = langfuse_with_dataset(two_briefs())

    run_on(two_briefs(), llm_client, langfuse_client)

    error_detail = read_output(langfuse_client, "item-airplane-mode")["error_detail"]
    assert isinstance(error_detail, str)
    assert error_detail.startswith("RuntimeError: xxx")
    assert len(error_detail) == 500


def test_a_brief_given_as_a_json_string_is_written_like_any_other() -> None:
    dataset_items = [make_dataset_item(json.dumps(airplane_mode_brief()), "item-as-text")]
    langfuse_client = langfuse_with_dataset(dataset_items)
    finished_briefs = FinishedBriefs()

    run_on(dataset_items, FakeLLMClient(), langfuse_client, finished_briefs)

    assert read_output(langfuse_client, "item-as-text")["status"] == "ok"
    assert finished_briefs.outcomes == [BriefOutcome(AIRPLANE_MODE_TOPIC, "ok", None)]


def test_each_brief_is_reported_once_with_its_topic_status_and_reason() -> None:
    llm_client = FakeLLMClient(
        failures_by_topic={AIRPLANE_MODE_TOPIC: LLMCallError("write_script", "refusal", "no")}
    )
    finished_briefs = FinishedBriefs()

    run_on(two_briefs(), llm_client, langfuse_with_dataset(two_briefs()), finished_briefs)

    assert sorted(finished_briefs.outcomes, key=lambda outcome: outcome.topic) == [
        BriefOutcome(WEATHERNEXT_TOPIC, "ok", None),
        BriefOutcome(AIRPLANE_MODE_TOPIC, "error", "openrouter:write_script: refusal (no status)"),
    ]


def test_a_brief_with_an_unreadable_topic_is_still_reported() -> None:
    dataset_items = [make_dataset_item(["not", "a", "brief"], "item-list")]
    finished_briefs = FinishedBriefs()

    run_on(
        dataset_items,
        FakeLLMClient(),
        langfuse_with_dataset(dataset_items),
        finished_briefs,
    )

    assert len(finished_briefs.outcomes) == 1
    assert finished_briefs.outcomes[0].status == "error"
    assert finished_briefs.outcomes[0].topic == "(no readable topic)"


def test_every_brief_is_written_with_the_one_prompt_fetched_before_the_run() -> None:
    llm_client = FakeLLMClient()

    run_on(two_briefs(), llm_client, langfuse_with_dataset(two_briefs()))

    assert llm_client.system_messages == ["You write scripts for reels. Say why."] * 2


def test_the_run_is_named_described_and_limited_to_five_briefs_at_once() -> None:
    langfuse_client = langfuse_with_dataset(two_briefs())

    run_on(two_briefs(), FakeLLMClient(), langfuse_client)

    experiment_call = langfuse_client.experiment_calls[0]
    assert experiment_call.name == "baseline"
    assert experiment_call.description == "Scriptwriter outputs on scriptwriter/v2/dev"
    assert experiment_call.max_concurrency == 5


def test_the_run_metadata_names_the_model_settings_prompt_version_and_dataset() -> None:
    langfuse_client = langfuse_with_dataset(two_briefs())

    run_on(two_briefs(), FakeLLMClient(), langfuse_client)

    assert langfuse_client.experiment_calls[0].metadata == {
        "model": "anthropic/claude-opus-5.5",
        "provider": "anthropic",
        "reasoning_effort": "medium",
        "prompt": (
            "scriptwriter/script_rules v4, scriptwriter/why_story v2, "
            "scriptwriter/how_it_works_story v3"
        ),
        "dataset": "scriptwriter/v2/dev",
        "briefs": "2 of 2",
    }


def test_only_the_dataset_items_given_are_sent_to_the_experiment() -> None:
    langfuse_client = langfuse_with_dataset(two_briefs())

    run_on(two_briefs()[:1], FakeLLMClient(), langfuse_client)

    assert langfuse_client.experiment_calls[0].dataset_item_ids == ["item-airplane-mode"]


def test_each_briefs_span_metadata_holds_only_its_own_cost_and_its_time() -> None:
    llm_client = FakeLLMClient(cost_by_topic={AIRPLANE_MODE_TOPIC: 0.07, WEATHERNEXT_TOPIC: 0.02})
    langfuse_client = langfuse_with_dataset(two_briefs())

    run_on(two_briefs(), llm_client, langfuse_client)

    airplane_mode_metadata = langfuse_client.span_metadata_by_dataset_item_id["item-airplane-mode"]
    weathernext_metadata = langfuse_client.span_metadata_by_dataset_item_id["item-weathernext"]
    assert isinstance(airplane_mode_metadata, dict)
    assert isinstance(weathernext_metadata, dict)
    assert airplane_mode_metadata["cost_usd"] == pytest.approx(0.07)
    assert weathernext_metadata["cost_usd"] == pytest.approx(0.02)
    assert airplane_mode_metadata["seconds"] >= 0


def test_a_failed_brief_still_records_what_its_model_call_cost() -> None:
    llm_client = FakeLLMClient(
        failures_by_topic={AIRPLANE_MODE_TOPIC: LLMCallError("write_script", "schema", "bad")},
        cost_by_topic={AIRPLANE_MODE_TOPIC: 0.05},
    )
    langfuse_client = langfuse_with_dataset(two_briefs())

    run_on(two_briefs(), llm_client, langfuse_client)

    airplane_mode_metadata = langfuse_client.span_metadata_by_dataset_item_id["item-airplane-mode"]
    assert isinstance(airplane_mode_metadata, dict)
    assert airplane_mode_metadata["cost_usd"] == pytest.approx(0.05)


def test_a_brief_with_no_reported_cost_records_the_cost_as_unknown() -> None:
    langfuse_client = langfuse_with_dataset(two_briefs())

    run_on(two_briefs(), FakeLLMClient(), langfuse_client)

    airplane_mode_metadata = langfuse_client.span_metadata_by_dataset_item_id["item-airplane-mode"]
    assert isinstance(airplane_mode_metadata, dict)
    assert airplane_mode_metadata["cost_usd"] is None


def test_the_summary_holds_the_full_run_name_the_link_and_the_counts() -> None:
    llm_client = FakeLLMClient(
        failures_by_topic={AIRPLANE_MODE_TOPIC: LLMCallError("write_script", "http", "down", 503)}
    )

    run_summary = run_scriptwriter_on_dataset(
        run_name="baseline",
        dataset_name=DATASET_NAME,
        dataset_items_to_run=two_briefs(),
        dataset_brief_count=2,
        langfuse_client=langfuse_with_dataset(two_briefs()),
        llm_client=llm_client,
        prompt_parts=SCRIPT_PROMPT_PARTS,
        on_brief_finished=FinishedBriefs().record,
    )

    assert run_summary.run_name == "baseline - 2026-11-30T14:30:00.000000Z"
    assert run_summary.experiment_url == "https://lf/run"
    assert run_summary.ok_count == 1
    assert run_summary.failed_count == 1
    assert run_summary.briefs_started_count == 2
    assert run_summary.were_all_briefs_reported


def test_a_brief_skipped_by_langfuse_shows_as_not_reported() -> None:
    langfuse_client = langfuse_with_dataset(two_briefs())
    langfuse_client.dataset_item_ids_skipped_before_the_task = {"item-weathernext"}

    run_summary = run_scriptwriter_on_dataset(
        run_name="baseline",
        dataset_name=DATASET_NAME,
        dataset_items_to_run=two_briefs(),
        dataset_brief_count=2,
        langfuse_client=langfuse_client,
        llm_client=FakeLLMClient(),
        prompt_parts=SCRIPT_PROMPT_PARTS,
        on_brief_finished=FinishedBriefs().record,
    )

    assert len(run_summary.brief_outcomes) == 1
    assert run_summary.briefs_started_count == 2
    assert not run_summary.were_all_briefs_reported


def test_a_report_callback_that_raises_does_not_stop_the_run_or_lose_the_count() -> None:
    def report_fails(brief_outcome: BriefOutcome) -> None:
        raise OSError("the terminal went away")

    langfuse_client = langfuse_with_dataset(two_briefs())

    run_summary = run_scriptwriter_on_dataset(
        run_name="baseline",
        dataset_name=DATASET_NAME,
        dataset_items_to_run=two_briefs(),
        dataset_brief_count=2,
        langfuse_client=langfuse_client,
        llm_client=FakeLLMClient(),
        prompt_parts=SCRIPT_PROMPT_PARTS,
        on_brief_finished=report_fails,
    )

    assert read_output(langfuse_client, "item-airplane-mode")["status"] == "ok"
    assert read_output(langfuse_client, "item-weathernext")["status"] == "ok"
    assert run_summary.ok_count == 2
    assert run_summary.were_all_briefs_reported


def test_an_experiment_item_that_is_not_a_dataset_item_becomes_an_error_output() -> None:
    finished_briefs = FinishedBriefs()
    langfuse_client = langfuse_with_dataset([])
    write_script_task = build_write_script_task(
        llm_client=FakeLLMClient(),
        prompt_parts=SCRIPT_PROMPT_PARTS,
        langfuse_client=langfuse_client,
        record_brief_outcome=finished_briefs.record,
    )
    local_experiment_item: ExperimentItem = {"input": airplane_mode_brief()}

    async def run_task_on_local_experiment_item() -> object:
        CURRENT_DATASET_ITEM_ID.set("local-item")
        task_output: object = write_script_task(item=local_experiment_item)
        if asyncio.iscoroutine(task_output):
            return await task_output
        return task_output

    output_for_langfuse = asyncio.run(run_task_on_local_experiment_item())

    assert output_for_langfuse == {
        "status": "error",
        "error_detail": "InvalidBriefError: experiment item is not a dataset item",
    }
    assert finished_briefs.outcomes == [
        BriefOutcome(
            "(no readable topic)",
            "error",
            "InvalidBriefError: experiment item is not a dataset item",
        )
    ]


# --- the code checks run inside the experiment ----------------------------------------------------


def run_and_summarise(
    dataset_items: list[DatasetItem],
    llm_client: FakeLLMClient,
    langfuse_client: FakeExperimentLangfuse,
) -> ScriptwriterRunSummary:
    return run_scriptwriter_on_dataset(
        run_name="baseline",
        dataset_name=DATASET_NAME,
        dataset_items_to_run=dataset_items,
        dataset_brief_count=len(dataset_items),
        langfuse_client=langfuse_client,
        llm_client=llm_client,
        prompt_parts=SCRIPT_PROMPT_PARTS,
        on_brief_finished=FinishedBriefs().record,
    )


def test_the_experiment_gets_one_evaluator_per_check_and_one_run_evaluator() -> None:
    langfuse_client = langfuse_with_dataset(two_briefs())

    run_on(two_briefs(), FakeLLMClient(), langfuse_client)

    [experiment_call] = langfuse_client.experiment_calls
    assert experiment_call.evaluator_names == [
        "evaluate_fact_tags_exist_in_brief",
        "evaluate_length_within_60_to_120_seconds",
        "evaluate_voiceover_fits_frame_duration",
        "evaluate_on_screen_text_is_short",
    ]
    assert experiment_call.run_evaluator_names == ["evaluate_code_check_pass_rates"]


def test_each_written_script_gets_its_four_check_scores_and_a_failed_one_gets_none() -> None:
    llm_client = FakeLLMClient(
        failures_by_topic={AIRPLANE_MODE_TOPIC: LLMCallError("write_script", "http", "down", 503)}
    )
    langfuse_client = langfuse_with_dataset(two_briefs())

    run_on(two_briefs(), llm_client, langfuse_client)

    assert langfuse_client.item_scores_by_dataset_item_id["item-airplane-mode"] == []
    weathernext_scores = langfuse_client.item_scores_by_dataset_item_id["item-weathernext"]
    assert [score.name for score in weathernext_scores] == list(CODE_CHECK_NAMES)
    assert {score.value for score in weathernext_scores} <= {"pass", "fail"}


def test_the_run_gets_a_pass_rate_per_check() -> None:
    langfuse_client = langfuse_with_dataset(two_briefs())

    run_on(two_briefs(), FakeLLMClient(), langfuse_client)

    assert [score.name for score in langfuse_client.run_scores] == [
        f"{check_name}_pass_rate" for check_name in CODE_CHECK_NAMES
    ]


def test_the_summary_counts_the_checks_from_the_finished_run() -> None:
    llm_client = FakeLLMClient(
        failures_by_topic={AIRPLANE_MODE_TOPIC: LLMCallError("write_script", "http", "down", 503)}
    )
    langfuse_client = langfuse_with_dataset(two_briefs())

    run_summary = run_and_summarise(two_briefs(), llm_client, langfuse_client)

    assert tuple(tally.check_name for tally in run_summary.code_check_tallies) == CODE_CHECK_NAMES
    for tally in run_summary.code_check_tallies:
        assert tally.written_count == 1
        assert tally.without_script_count == 1
        assert tally.not_checked_count == 0


def test_a_check_that_crashes_loses_only_its_own_scores(monkeypatch: pytest.MonkeyPatch) -> None:
    def crashing_check(frames: object) -> object:
        raise RuntimeError("the check broke")

    monkeypatch.setattr(
        code_check_evaluators, "check_voiceover_fits_frame_duration", crashing_check
    )
    langfuse_client = langfuse_with_dataset(two_briefs())

    run_summary = run_and_summarise(two_briefs(), FakeLLMClient(), langfuse_client)

    airplane_mode_scores = langfuse_client.item_scores_by_dataset_item_id["item-airplane-mode"]
    assert [score.name for score in airplane_mode_scores] == [
        "fact_tags_exist_in_brief",
        "length_within_60_to_120_seconds",
        "on_screen_text_is_short",
    ]
    voiceover_tally = run_summary.code_check_tallies[2]
    assert voiceover_tally.check_name == "voiceover_fits_frame_duration"
    assert voiceover_tally.not_checked_count == 2


def test_a_limited_run_says_in_its_details_how_many_of_the_datasets_briefs_it_covered() -> None:
    langfuse_client = langfuse_with_dataset(two_briefs())

    run_scriptwriter_on_dataset(
        run_name="trial",
        dataset_name=DATASET_NAME,
        dataset_items_to_run=two_briefs()[:1],
        dataset_brief_count=2,
        langfuse_client=langfuse_client,
        llm_client=FakeLLMClient(),
        prompt_parts=SCRIPT_PROMPT_PARTS,
        on_brief_finished=FinishedBriefs().record,
    )

    run_metadata = langfuse_client.experiment_calls[0].metadata
    assert run_metadata is not None
    assert run_metadata["briefs"] == "1 of 2"


def test_a_run_on_the_stress_test_dataset_names_that_dataset_in_its_details() -> None:
    langfuse_client = langfuse_with_dataset(two_briefs(), STRESS_TEST_DATASET_NAME)

    run_scriptwriter_on_dataset(
        run_name="stress",
        dataset_name=STRESS_TEST_DATASET_NAME,
        dataset_items_to_run=two_briefs(),
        dataset_brief_count=2,
        langfuse_client=langfuse_client,
        llm_client=FakeLLMClient(),
        prompt_parts=SCRIPT_PROMPT_PARTS,
        on_brief_finished=FinishedBriefs().record,
    )

    experiment_call = langfuse_client.experiment_calls[0]
    assert experiment_call.description == "Scriptwriter outputs on scriptwriter/stress-test"
    assert experiment_call.metadata is not None
    assert experiment_call.metadata["dataset"] == "scriptwriter/stress-test"
    assert experiment_call.metadata["briefs"] == "2 of 2"
