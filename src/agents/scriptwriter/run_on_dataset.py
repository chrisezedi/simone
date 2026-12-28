"""Run the scriptwriter over the test briefs as one Langfuse experiment.

Where it sits in the flow: brief → model input → script → storyboard markdown → **Langfuse**.
Each dataset item of the chosen dataset (``scriptwriter/v2/dev`` by default, or
``scriptwriter/stress-test``) holds one brief. Langfuse runs
our task once per dataset item; the task writes that brief's script (``write_script``) and
returns the output, which Langfuse saves as the dataset item's output. The checks that must
pass before this run starts are in ``startup_checks``.

Every written script is also scored on the four code checks while the run goes: Langfuse runs
one evaluator per check on each dataset item and one run evaluator for the pass rates
(``code_check_evaluators``, ADR 0022). The run's summary counts the check results from the
finished run, so the commands can print them without reading anything back.

Why the task looks the way it does:
- It is ``async`` and runs the blocking model call with ``asyncio.to_thread``. That copies the
  current context into the worker thread, so the model call's Langfuse generation nests under
  the dataset item's trace, and its cost lands on this brief's own cost meter (``metered()``).
- Any exception becomes the dataset item's error output. The Langfuse SDK only logs a task that
  raises and leaves the dataset item without an output, so the task never lets one escape.
- Its cost and time go in the dataset item span's metadata, not in the output, so the output
  keeps the shape the spec fixed.
"""

import asyncio
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from langfuse.api import DatasetItem
from langfuse.experiment import (
    EvaluatorFunction,
    ExperimentItem,
    ExperimentItemResult,
    RunEvaluatorFunction,
    TaskFunction,
)
from pydantic import JsonValue

from agents.scriptwriter.brief_to_model_input import (
    UNREADABLE_TOPIC,
    InvalidBriefError,
    UnvalidatedBrief,
    read_topic_or_placeholder,
)
from agents.scriptwriter.code_check_evaluators import (
    CODE_CHECK_EVALUATORS,
    CheckTally,
    evaluate_code_check_pass_rates,
    tally_code_checks_of_item_results,
)
from agents.scriptwriter.script_prompt import ScriptPromptParts, build_script_prompt
from agents.scriptwriter.write_script import (
    FailedScriptOutput,
    ScriptOutputForDatasetItem,
    ScriptwriterLLMClient,
    write_script_for_brief,
)
from core.config import SCRIPTWRITER_PINS
from core.costs import CostMeter, metered
from core.llm.errors import LLMCallError
from core.prompt_store import PromptUnavailableError

logger = logging.getLogger(__name__)

# New runs go on the run dataset by default: the 15 passed briefs without the facts the owner
# graded false (ADR 0023). They can go on the stress-test dataset instead: the gated briefs of
# Simone's hard stress-test topics (ADR 0026). The history datasets are only read, so the review
# page still finds older runs.
SCRIPTWRITER_RUN_DATASET_NAME = "scriptwriter/v2/dev"
SCRIPTWRITER_STRESS_TEST_DATASET_NAME = "scriptwriter/stress-test"
SCRIPTWRITER_HISTORY_DATASET_NAMES = ("scriptwriter/v1/dev",)
# 15 briefs finish quickly at 5 at a time, and the LLM client retries rate limits itself.
MAX_BRIEFS_WRITTEN_AT_ONCE = 5
# Long enough to name what went wrong, short enough that a huge message can't fill the output.
MAX_ERROR_DETAIL_CHARACTERS = 500

# Whether one brief's script was written ("ok") or not ("error"), as its output's status says.
BriefStatus = Literal["ok", "error"]


# --- the parts of the Langfuse client the scriptwriter uses --------------------------------------
# ``get_dataset`` and ``ScriptwriterDataset`` are used by ``startup_checks``; the rest is used here.


class ScriptwriterDataset(Protocol):
    """The part of Langfuse's ``DatasetClient`` the startup checks use."""

    @property
    def items(self) -> Sequence[DatasetItem]: ...


class FinishedLangfuseExperiment(Protocol):
    """The part of Langfuse's ``ExperimentResult`` used here: a run that has finished."""

    @property
    def run_name(self) -> str: ...
    @property
    def experiment_url(self) -> str | None: ...
    @property
    def item_results(self) -> Sequence[ExperimentItemResult]: ...


class ScriptwriterLangfuseClient(Protocol):
    """The part of the ``Langfuse`` client the scriptwriter uses. It must be the LLM client's own
    Langfuse client, so each model call's generation nests under its dataset item's trace."""

    def get_dataset(self, name: str) -> ScriptwriterDataset: ...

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
    ) -> FinishedLangfuseExperiment: ...

    def update_current_span(self, *, metadata: dict[str, float | None]) -> None: ...


# --- what the run reports back --------------------------------------------------------------------


@dataclass(frozen=True)
class BriefOutcome:
    """How one brief went, for the line the command prints when it finishes."""

    topic: str
    status: BriefStatus
    error_detail: str | None


@dataclass(frozen=True)
class ScriptwriterRunSummary:
    """What a finished run reports: its full name, its Langfuse link and how each brief went.

    ``briefs_started_count`` is how many dataset items were sent to Langfuse. Langfuse can skip
    a dataset item before our task runs, so fewer outcomes than that means some went unreported.
    """

    run_name: str  # the full name, with the timestamp Langfuse adds
    experiment_url: str | None
    brief_outcomes: list[BriefOutcome]
    briefs_started_count: int
    code_check_tallies: tuple[CheckTally, ...]  # one per check, counted from the finished run

    @property
    def ok_count(self) -> int:
        return self.count_briefs_with_status("ok")

    @property
    def failed_count(self) -> int:
        return self.count_briefs_with_status("error")

    @property
    def were_all_briefs_reported(self) -> bool:
        return len(self.brief_outcomes) == self.briefs_started_count

    def count_briefs_with_status(self, status: BriefStatus) -> int:
        matching_count = 0
        for brief_outcome in self.brief_outcomes:
            if brief_outcome.status == status:
                matching_count += 1
        return matching_count


# --- the run --------------------------------------------------------------------------------------


def run_scriptwriter_on_dataset(
    *,
    run_name: str,
    dataset_name: str,
    dataset_items_to_run: Sequence[DatasetItem],
    dataset_brief_count: int,
    langfuse_client: ScriptwriterLangfuseClient,
    llm_client: ScriptwriterLLMClient,
    prompt_parts: ScriptPromptParts,
    on_brief_finished: Callable[[BriefOutcome], None],
    extra_run_metadata: Mapping[str, str] | None = None,
) -> ScriptwriterRunSummary:
    """Write a script for each given dataset item, as one Langfuse experiment named ``run_name``.

    Langfuse adds a timestamp to the name, so reusing a name never merges two runs.
    ``dataset_name`` is the dataset the items come from; the run's description and details
    name it.
    ``dataset_brief_count`` is how many briefs the whole dataset has; the run's details say
    "1 of 15" for a trial run on fewer, so it isn't mistaken for a full run.
    ``on_brief_finished`` is called once for each brief as soon as it finishes; if it raises,
    the error is logged and the run goes on. ``extra_run_metadata`` is added to the run's
    Langfuse metadata.
    """
    brief_outcomes: list[BriefOutcome] = []

    # Every task runs on the experiment's one event loop thread, so no lock is needed here.
    def record_brief_outcome(brief_outcome: BriefOutcome) -> None:
        # Kept first, so the summary counts the brief even if the callback below raises.
        brief_outcomes.append(brief_outcome)
        on_brief_finished(brief_outcome)

    write_script_task = build_write_script_task(
        llm_client=llm_client,
        prompt_parts=prompt_parts,
        langfuse_client=langfuse_client,
        record_brief_outcome=record_brief_outcome,
    )
    run_metadata = build_run_metadata(
        prompt_parts,
        dataset_name=dataset_name,
        briefs_run_count=len(dataset_items_to_run),
        dataset_brief_count=dataset_brief_count,
    )
    run_metadata.update(extra_run_metadata or {})
    finished_experiment = start_langfuse_experiment(
        langfuse_client,
        run_name,
        describe_run(dataset_name),
        dataset_items_to_run,
        write_script_task,
        run_metadata,
    )
    return ScriptwriterRunSummary(
        run_name=finished_experiment.run_name,
        experiment_url=finished_experiment.experiment_url,
        brief_outcomes=brief_outcomes,
        briefs_started_count=len(dataset_items_to_run),
        code_check_tallies=tally_code_checks_of_item_results(finished_experiment.item_results),
    )


def start_langfuse_experiment(
    langfuse_client: ScriptwriterLangfuseClient,
    run_name: str,
    run_description: str,
    dataset_items_to_run: Sequence[DatasetItem],
    write_script_task: TaskFunction,
    run_metadata: dict[str, str],
) -> FinishedLangfuseExperiment:
    """Run the task on every given dataset item, with the code checks on each written script;
    returns once every one has finished."""
    # The client's run_experiment, not the dataset's, so a --limit run can pass only some
    # dataset items.
    # Each DatasetItem carries its dataset ID, which is what links the run to the dataset.
    return langfuse_client.run_experiment(
        name=run_name,
        description=run_description,
        data=list(dataset_items_to_run),
        task=write_script_task,
        # One evaluator per check, so a check that crashes loses only its own score.
        evaluators=list(CODE_CHECK_EVALUATORS),
        run_evaluators=[evaluate_code_check_pass_rates],
        max_concurrency=MAX_BRIEFS_WRITTEN_AT_ONCE,
        metadata=run_metadata,
    )


def describe_run(dataset_name: str) -> str:
    """The run's description in Langfuse, e.g. "Scriptwriter outputs on scriptwriter/v2/dev"."""
    return f"Scriptwriter outputs on {dataset_name}"


def build_run_metadata(
    prompt_parts: ScriptPromptParts,
    *,
    dataset_name: str,
    briefs_run_count: int,
    dataset_brief_count: int,
) -> dict[str, str]:
    """What produced this run's scripts, so two runs can be compared knowing what changed.

    Langfuse wants string values in run metadata.
    """
    write_script_model_pin = SCRIPTWRITER_PINS.steps["write_script"]
    return {
        "model": write_script_model_pin.model,
        "provider": write_script_model_pin.provider,
        "reasoning_effort": write_script_model_pin.reasoning_effort,
        "prompt": prompt_parts.describe_versions(),
        "dataset": dataset_name,
        "briefs": f"{briefs_run_count} of {dataset_brief_count}",
    }


# --- one brief: the task Langfuse runs for each dataset item -------------------------------------


def build_write_script_task(
    *,
    llm_client: ScriptwriterLLMClient,
    prompt_parts: ScriptPromptParts,
    langfuse_client: ScriptwriterLangfuseClient,
    record_brief_outcome: Callable[[BriefOutcome], None],
) -> TaskFunction:
    """The task Langfuse runs once per dataset item.

    Langfuse calls the task with only ``item``, so the other arguments are bound here: the
    task is a small function that remembers them and passes them on to
    ``write_and_record_script``.
    """

    # Langfuse calls the task with the keyword ``item``, so that name is fixed by the SDK.
    async def write_script_for_experiment_item(
        *, item: ExperimentItem, **unused_keyword_arguments: object
    ) -> JsonValue:
        return await write_and_record_script(
            item,
            llm_client=llm_client,
            prompt_parts=prompt_parts,
            langfuse_client=langfuse_client,
            record_brief_outcome=record_brief_outcome,
        )

    return write_script_for_experiment_item


async def write_and_record_script(
    experiment_item: ExperimentItem,
    *,
    llm_client: ScriptwriterLLMClient,
    prompt_parts: ScriptPromptParts,
    langfuse_client: ScriptwriterLangfuseClient,
    record_brief_outcome: Callable[[BriefOutcome], None],
) -> JsonValue:
    """Write one dataset item's script and record how it went. Never raises.

    The steps:
    1. write the brief's script, or describe why it couldn't be written;
    2. put the brief's cost and time on the dataset item's span in Langfuse;
    3. report the brief's outcome (its topic, ok or error) to ``record_brief_outcome``;
    4. return the output, which Langfuse saves as the dataset item's output.
    """
    started_at = time.monotonic()
    # A fresh meter per brief, so each brief's metadata holds only its own cost.
    with metered() as cost_meter:
        script_output = await write_script_or_describe_failure(
            experiment_item, llm_client=llm_client, prompt_parts=prompt_parts
        )
    seconds_taken = time.monotonic() - started_at
    record_cost_and_time_on_dataset_item_span(langfuse_client, cost_meter, seconds_taken)
    report_brief_outcome_without_raising(
        record_brief_outcome, build_brief_outcome(experiment_item, script_output)
    )
    output_for_langfuse: JsonValue = script_output.model_dump(mode="json")
    return output_for_langfuse


async def write_script_or_describe_failure(
    experiment_item: ExperimentItem,
    *,
    llm_client: ScriptwriterLLMClient,
    prompt_parts: ScriptPromptParts,
) -> ScriptOutputForDatasetItem:
    """The dataset item's written script, or a ``FailedScriptOutput`` saying why. Never raises."""
    try:
        unvalidated_brief = read_brief_from_experiment_item(experiment_item)
        prompt = build_script_prompt(unvalidated_brief, prompt_parts)
        return await asyncio.to_thread(
            write_script_for_brief, unvalidated_brief, llm_client=llm_client, prompt=prompt
        )
    except Exception as error:
        # One broken brief or failed call must not stop the run: it becomes this dataset
        # item's output.
        return FailedScriptOutput(error_detail=describe_failure(error))


def read_brief_from_experiment_item(experiment_item: ExperimentItem) -> UnvalidatedBrief:
    """The brief stored as the dataset item's input, not yet checked.

    Langfuse can also run a task on plain local data; this run only ever passes dataset items,
    so anything else raises ``InvalidBriefError`` and becomes its error output.
    """
    if not isinstance(experiment_item, DatasetItem):
        raise InvalidBriefError("experiment item is not a dataset item")
    unvalidated_brief: UnvalidatedBrief = experiment_item.input
    return unvalidated_brief


def describe_failure(error: Exception) -> str:
    """A short, safe reason to save as the dataset item's output.

    Simone's own errors (``LLMCallError``, ``PromptUnavailableError``) already have one that
    never holds keys or response bodies. Every other error, ``InvalidBriefError`` included, is
    written as ``<Type>: <message>``, cut to ``MAX_ERROR_DETAIL_CHARACTERS``.
    """
    if isinstance(error, (LLMCallError, PromptUnavailableError)):
        return error.error_detail()
    # Other errors have no short form of their own. The type says what kind of failure it was
    # and the message says why; ``InvalidBriefError``'s message is ours and never echoes the
    # brief. The cut stops an unexpectedly huge message from filling the output.
    error_description = f"{type(error).__name__}: {error}"
    return error_description[:MAX_ERROR_DETAIL_CHARACTERS]


def record_cost_and_time_on_dataset_item_span(
    langfuse_client: ScriptwriterLangfuseClient, cost_meter: CostMeter, seconds_taken: float
) -> None:
    """Put this brief's real cost (from OpenRouter, ``None`` when unknown) and time on its span.

    The current span here is the dataset item's task span, opened by Langfuse around this task.
    """
    cost_usd = cost_meter.summary()["total"]
    try:
        langfuse_client.update_current_span(
            metadata={"cost_usd": cost_usd, "seconds": round(seconds_taken, 2)}
        )
    except Exception:
        # The cost is extra information; losing it must not lose the script that was written.
        logger.warning(
            "could not record the cost and time on the dataset item's span", exc_info=True
        )


def report_brief_outcome_without_raising(
    record_brief_outcome: Callable[[BriefOutcome], None], brief_outcome: BriefOutcome
) -> None:
    """Pass the outcome on; if that raises (say, printing fails), log it and carry on."""
    try:
        record_brief_outcome(brief_outcome)
    except Exception:
        # Reporting is extra; a failure here must not lose the script that was written.
        logger.warning("could not report a finished brief", exc_info=True)


def build_brief_outcome(
    experiment_item: ExperimentItem, script_output: ScriptOutputForDatasetItem
) -> BriefOutcome:
    """How one brief went, for the printed line: its topic, ok or error, and why it failed."""
    topic = read_topic_of_experiment_item(experiment_item)
    if isinstance(script_output, FailedScriptOutput):
        return BriefOutcome(topic=topic, status="error", error_detail=script_output.error_detail)
    return BriefOutcome(topic=topic, status="ok", error_detail=None)


def read_topic_of_experiment_item(experiment_item: ExperimentItem) -> str:
    """The brief's topic, or a placeholder when it can't be read (even from a broken brief)."""
    try:
        unvalidated_brief = read_brief_from_experiment_item(experiment_item)
    except InvalidBriefError:
        return UNREADABLE_TOPIC
    return read_topic_or_placeholder(unvalidated_brief)
