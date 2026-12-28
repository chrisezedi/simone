"""Test one scriptwriter judge against the answer key: one improving run, or the final check.

    uv run --env-file .env python -m scripts.test_scriptwriter_judge \\
        --judge hook_grabs_attention --name hook-judge-v1
    uv run --env-file .env python -m scripts.test_scriptwriter_judge \\
        --judge hook_grabs_attention --name hook-judge-v3 --final

    --judge           the judge to test (required)
    --set N           the test set to run on (default: the highest set number of this judge)
    --prompt-version  the judge prompt version (default: its production version)
    --model           an OpenRouter model ID to try instead of the judge's pin
    --name            a label for the run (default: the date and time); Langfuse adds a timestamp
    --final           run the final check (five runs) instead of one improving run

Before anything is paid for, in this order: the settings; the judges' prompt files must match
Langfuse ``production`` (only ``prompts/scriptwriter-judges/`` is read; this check is skipped
with ``--prompt-version``); the prompt is fetched; the test set is fetched and every item read; the
Langfuse project is read for the trace links. Nothing is ever uploaded.

With ``SIMONE_USE_LOCAL_PROMPTS=true`` the judge's prompt file on this branch is tested instead,
and the run's metadata says so. ``--final`` and ``--prompt-version`` are then refused: only a
wording that is in Langfuse can lock a judge.

Then the judge runs once on every script of the set, as one Langfuse experiment on the set's
dataset (``agents.scriptwriter.judge_test_run``): each item gets ``verdict`` and ``agreement``
scores, the run gets ``fails_caught`` and ``passes_kept``. The report is printed from the
finished run.
This is the improving mode: one run can't make a judge trusted (that is the final check's job),
so a missed bar is shown but doesn't change the exit code.

With ``--final``, after the same startup (done once), the judge runs
``SCRIPT_JUDGE_FINAL_CHECK_RUNS`` (5) times on the same set, prompt and model, one experiment
after another, named ``<name> final 1 of 5`` and so on; each run's metadata adds
``final_check`` (the name) and ``final_check_run`` (``k of 5``), and each run keeps its own
scores. Only a progress line is printed per run, then one final-check report
(``agents.scriptwriter.judge_final_check``): the four bars, the flip rate included, the verdict, the
scripts that flipped and, when trusted, the ``LOCKED_SCRIPT_JUDGES`` entry to paste. A final
check is all five runs or nothing: when a run stops, the runs finished are counted and there is
no verdict.

Exit codes: 0 the improving report was printed, or the final check says trusted; 1 bad
arguments; 2 couldn't start (settings, Langfuse, prompt, set) or the run stopped; 3 the final
check ran and the judge is not trusted, or is trusted only on few fails.
"""

import argparse
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from langfuse.api import DatasetItem, NotFoundError, PaginatedDatasets

from agents.scriptwriter.judge_final_check import (
    FinalCheckDescription,
    build_final_check_report,
    check_final_runs,
)
from agents.scriptwriter.judge_test_run import (
    JudgedSetItem,
    JudgeTestRunDescription,
    LangfuseTraceUrlBuilder,
    NumberedSetItem,
    UnreadableSetItemError,
    build_judge_task,
    build_judge_test_report,
    evaluate_fails_caught_and_passes_kept,
    evaluate_verdict_and_agreement,
    pair_set_items_with_outputs,
    read_judge_test_set_items,
)
from agents.scriptwriter.judge_test_set import build_judge_test_set_name, find_highest_set_number
from agents.scriptwriter.run_on_dataset import ScriptwriterLangfuseClient
from agents.scriptwriter.script_judges import (
    ALL_SCRIPT_JUDGE_NAMES,
    JUDGE_STEP_BY_JUDGE_NAME,
    ScriptJudgeName,
)
from agents.scriptwriter.write_script import ScriptwriterLLMClient
from core.config import (
    SCRIPT_JUDGE_FINAL_CHECK_RUNS,
    SCRIPT_JUDGE_PINS,
    ConfigError,
    load_settings_from_env,
    require_langfuse_keys,
)
from core.costs import metered
from core.db.briefs_repo import Pins, StepPin
from core.llm.client import LLMClient
from core.local_prompt_source import LocalPromptSource
from core.prompt_store import (
    FetchedPrompt,
    LangfusePromptSource,
    PromptFetcher,
    PromptUnavailableError,
)
from core.prompt_sync import (
    UPLOAD_OR_USE_LOCAL_PROMPTS,
    PromptSyncError,
    list_agent_prompts_differing_from_production,
)
from scripts.build_scriptwriter_review_page import LangfuseProjectsApi
from scripts.local_prompt_run_record import (
    build_local_prompt_run_metadata,
    local_prompts_notice,
)
from scripts.push_prompts import PROMPTS_FOLDER, describe_current_git_commit
from scripts.run_scriptwriter import default_run_name

# The judges' prompt files are in prompts/scriptwriter-judges/, named scriptwriter-judges/<x>.
SCRIPT_JUDGES_AGENT_NAME = "scriptwriter-judges"
BUILD_SET_COMMAND = (
    "uv run --env-file .env python -m scripts.build_scriptwriter_judge_test_set "
    "--judge {judge} --apply"
)
# A test set is small (tens of scripts); 5 at a time finishes quickly, and the LLM client
# retries rate limits itself.
MAX_SCRIPTS_JUDGED_AT_ONCE = 5
DATASETS_PER_LISTING_PAGE = 100


# --- the parts of Langfuse used here --------------------------------------------------------------


class LangfuseDatasetsListingApi(Protocol):
    """Langfuse's ``api.datasets``: only ``list``, to find a judge's highest set number."""

    def list(self, *, page: int | None = None, limit: int | None = None) -> PaginatedDatasets: ...


class JudgeTestLangfuseApi(Protocol):
    """The Langfuse client's ``api``: datasets for the set number, projects for trace links."""

    @property
    def datasets(self) -> LangfuseDatasetsListingApi: ...

    @property
    def projects(self) -> LangfuseProjectsApi: ...


class JudgeTestLangfuseClient(ScriptwriterLangfuseClient, PromptFetcher, Protocol):
    """The one Langfuse client: fetching prompts, the set, and the experiment."""

    @property
    def api(self) -> JudgeTestLangfuseApi: ...


@dataclass(frozen=True)
class JudgeTestConnections:
    """Every service the command talks to. Tests build this from fakes.

    In a real run ``langfuse_client`` is ``llm_client.langfuse``, so each judge call nests under
    its set item's trace in the experiment.
    """

    llm_client: ScriptwriterLLMClient
    langfuse_client: JudgeTestLangfuseClient
    langfuse_base_url: str
    # The Langfuse client sends traces in the background; this sends any still waiting.
    send_pending_traces_to_langfuse: Callable[[], None]
    use_local_prompts: bool = False  # test the prompt file instead of Langfuse's prompt


def connect_to_services(judge_pins: Pins) -> JudgeTestConnections:
    """Read the settings and build the clients with these pins. Makes no network call."""
    settings = load_settings_from_env()
    keys = require_langfuse_keys(settings)
    # Tracing on, so each judge call shows under its item with its own step, model and cost.
    llm_client = LLMClient(settings, judge_pins, tracing_enabled=True)
    return JudgeTestConnections(
        llm_client=llm_client,
        langfuse_client=llm_client.langfuse,
        langfuse_base_url=keys.base_url,
        send_pending_traces_to_langfuse=llm_client.flush,
        use_local_prompts=settings.use_local_prompts,
    )


class JudgeTestStartupError(Exception):
    """Something the run needs is missing; the message is safe to print."""


class ArgumentsStopTheCommandError(Exception):
    """Raised while reading the arguments: stop with this exit code (0 after --help, 1 for
    bad arguments) before anything is connected to."""

    def __init__(self, exit_code: int) -> None:
        super().__init__(f"stop with exit code {exit_code}")
        self.exit_code = exit_code


@dataclass(frozen=True)
class JudgeTestOptions:
    """The checked options; ``None`` means "the default" (highest set, production prompt,
    the pinned model)."""

    judge_name: ScriptJudgeName
    set_number: int | None
    prompt_version: int | None
    model: str | None
    run_name: str
    is_final_check: bool


@dataclass(frozen=True)
class ReadyJudgeTest:
    """Everything fetched before the paid run."""

    prompt: FetchedPrompt
    set_name: str
    set_number: int
    dataset_items: list[DatasetItem]
    set_items: list[NumberedSetItem]
    langfuse_trace_url_for: LangfuseTraceUrlBuilder
    # What a run on the local prompt file adds to its metadata; empty with Langfuse.
    local_prompt_run_metadata: Mapping[str, str]


# --- the command ----------------------------------------------------------------------------------


def main(
    argv: Sequence[str] | None = None,
    *,
    connect: Callable[[Pins], JudgeTestConnections] = connect_to_services,
    describe_git_commit: Callable[[], str] = describe_current_git_commit,
    now: Callable[[], datetime] = datetime.now,
) -> int:
    """Run the command and return its exit code (see the module docstring)."""
    try:
        options = read_options(argv, now)
    except ArgumentsStopTheCommandError as stop:
        return stop.exit_code
    judge_pins = build_judge_pins(options.judge_name, options.model)
    try:
        connections = connect(judge_pins)
    except ConfigError as config_error:
        print(f"Couldn't start: {config_error}")
        return 2
    except Exception as error:
        print(f"Couldn't start: unexpected error ({type(error).__name__})")
        return 2
    try:
        return prepare_then_run(connections, options, judge_pins, describe_git_commit)
    finally:
        # Whatever happened, send the traces still waiting, so no judge call's trace is lost.
        connections.send_pending_traces_to_langfuse()


def prepare_then_run(
    connections: JudgeTestConnections,
    options: JudgeTestOptions,
    judge_pins: Pins,
    describe_git_commit: Callable[[], str],
) -> int:
    try:
        ready_test = prepare_judge_test(connections, options, describe_git_commit)
    except JudgeTestStartupError as startup_error:
        print(f"Couldn't start: {startup_error}")
        return 2
    try:
        if options.is_final_check:
            return run_final_check_and_print_report(connections, options, judge_pins, ready_test)
        run_judge_test_and_print_report(connections, options, judge_pins, ready_test)
    except FinalCheckStoppedError as stopped:
        print(
            f"The final check stopped: {stopped.runs_finished} of {stopped.run_count} runs "
            f"finished ({stopped.error_type_name}); no verdict"
        )
        return 2
    except Exception as error:
        # Its message could hold a key or a response body, so only its type is printed.
        print(f"The run stopped: {type(error).__name__}")
        return 2
    return 0


# --- the arguments --------------------------------------------------------------------------------


def read_options(argv: Sequence[str] | None, now: Callable[[], datetime]) -> JudgeTestOptions:
    """Read and check the arguments. Raises ``ArgumentsStopTheCommandError``."""
    parser = argparse.ArgumentParser(description="Test a scriptwriter judge (one run).")
    parser.add_argument("--judge", required=True, choices=list(ALL_SCRIPT_JUDGE_NAMES))
    parser.add_argument("--set", type=int, help="the test set number (default: the highest)")
    parser.add_argument(
        "--prompt-version", type=int, help="the prompt version (default: production)"
    )
    parser.add_argument("--model", help="an OpenRouter model ID instead of the judge's pin")
    parser.add_argument("--name", help="label for the run (default: the date and time)")
    parser.add_argument(
        "--final", action="store_true", help="run the final check (five runs) instead"
    )
    try:
        parsed_arguments = parser.parse_args(argv)
    except SystemExit as argparse_stop:
        # argparse ends the program itself (0 after --help, 2 for a bad argument); catching it
        # lets main return its own exit code, and lets tests call main.
        raise ArgumentsStopTheCommandError(0 if argparse_stop.code == 0 else 1) from None
    judge_argument: str = parsed_arguments.judge
    set_number: int | None = parsed_arguments.set
    prompt_version: int | None = parsed_arguments.prompt_version
    model: str | None = parsed_arguments.model
    run_name: str | None = parsed_arguments.name
    is_final_check: bool = parsed_arguments.final
    if set_number is not None and set_number < 1:
        print("--set must be 1 or more")
        raise ArgumentsStopTheCommandError(1)
    if prompt_version is not None and prompt_version < 1:
        print("--prompt-version must be 1 or more")
        raise ArgumentsStopTheCommandError(1)
    if model is not None and not model.strip():
        print("--model must not be blank")
        raise ArgumentsStopTheCommandError(1)
    if run_name is not None and not run_name.strip():
        print("--name must not be blank")
        raise ArgumentsStopTheCommandError(1)
    return JudgeTestOptions(
        judge_name=find_judge_name(judge_argument),
        set_number=set_number,
        prompt_version=prompt_version,
        model=model.strip() if model is not None else None,
        run_name=run_name.strip() if run_name is not None else default_run_name(now()),
        is_final_check=is_final_check,
    )


def find_judge_name(judge_argument: str) -> ScriptJudgeName:
    """The typed judge name; argparse already refused any other value."""
    for judge_name in ALL_SCRIPT_JUDGE_NAMES:
        if judge_name == judge_argument:
            return judge_name
    raise ArgumentsStopTheCommandError(1)


def build_judge_pins(judge_name: ScriptJudgeName, model: str | None) -> Pins:
    """``SCRIPT_JUDGE_PINS``, with this judge's step on ``--model`` when one is given.

    The provider is the model ID's prefix (``openai/...`` → ``openai``): the LLM client asks
    OpenRouter for exactly the pinned provider, so keeping ``anthropic`` would refuse any other
    company's model. The other judges' steps are kept as they are.
    """
    if model is None:
        return SCRIPT_JUDGE_PINS
    step_name = JUDGE_STEP_BY_JUDGE_NAME[judge_name]
    pinned = SCRIPT_JUDGE_PINS.steps[step_name]
    provider = model.split("/", 1)[0]
    overridden_pin = StepPin(
        model=model, provider=provider, reasoning_effort=pinned.reasoning_effort
    )
    steps = dict(SCRIPT_JUDGE_PINS.steps)
    steps[step_name] = overridden_pin
    return SCRIPT_JUDGE_PINS.model_copy(update={"steps": steps})


# --- before anything is paid for ------------------------------------------------------------------


def prepare_judge_test(
    connections: JudgeTestConnections,
    options: JudgeTestOptions,
    describe_git_commit: Callable[[], str],
) -> ReadyJudgeTest:
    """Get the prompt and the set, and read the project. Raises
    ``JudgeTestStartupError``; nothing here is paid for."""
    langfuse_client = connections.langfuse_client
    local_prompt_run_metadata: dict[str, str] = {}
    if connections.use_local_prompts:
        refuse_options_that_need_langfuse_prompts(options)
        prompt = read_local_judge_prompt(options.judge_name)
        git_commit = describe_git_commit()
        local_prompt_run_metadata = build_local_prompt_run_metadata(
            {prompt.name: prompt.text}, git_commit
        )
        print(local_prompts_notice(git_commit))
    else:
        if options.prompt_version is None:
            check_judge_prompts_match_production(langfuse_client)
        prompt = fetch_judge_prompt(langfuse_client, options.judge_name, options.prompt_version)
    set_number = options.set_number
    if set_number is None:
        set_number = find_judges_highest_set_number(langfuse_client, options.judge_name)
    set_name = build_judge_test_set_name(options.judge_name, set_number)
    dataset_items = fetch_set_items(langfuse_client, set_name)
    try:
        set_items = read_judge_test_set_items(dataset_items)
    except UnreadableSetItemError as unreadable:
        raise JudgeTestStartupError(str(unreadable)) from None
    return ReadyJudgeTest(
        prompt=prompt,
        set_name=set_name,
        set_number=set_number,
        dataset_items=dataset_items,
        set_items=set_items,
        langfuse_trace_url_for=make_langfuse_trace_url_builder(
            connections.langfuse_base_url, read_project_id(langfuse_client)
        ),
        local_prompt_run_metadata=local_prompt_run_metadata,
    )


def refuse_options_that_need_langfuse_prompts(options: JudgeTestOptions) -> None:
    """A local file has no version and has never been uploaded, so it can't stand in for a
    version or lock a judge."""
    if options.is_final_check:
        raise JudgeTestStartupError(
            "--final can't be used with local prompts, because its result locks a judge. "
            "Upload the prompt from main, then run it with SIMONE_USE_LOCAL_PROMPTS=false."
        )
    if options.prompt_version is not None:
        raise JudgeTestStartupError(
            "--prompt-version can't be used with local prompts: the file is the only version."
        )


def read_local_judge_prompt(judge_name: ScriptJudgeName) -> FetchedPrompt:
    """The judge's prompt file as it is on this branch."""
    try:
        return LocalPromptSource(PROMPTS_FOLDER).get(f"{SCRIPT_JUDGES_AGENT_NAME}/{judge_name}")
    except (PromptSyncError, PromptUnavailableError) as prompt_error:
        raise JudgeTestStartupError(str(prompt_error)) from None


def check_judge_prompts_match_production(prompt_fetcher: PromptFetcher) -> None:
    """Stop unless every judge prompt file matches Langfuse ``production``. Only the judges'
    prompts are read: another agent's unfinished edit must not block a judge test."""
    try:
        differing_prompt_names = list_agent_prompts_differing_from_production(
            PROMPTS_FOLDER, SCRIPT_JUDGES_AGENT_NAME, prompt_fetcher
        )
    except PromptSyncError as sync_error:
        raise JudgeTestStartupError(str(sync_error)) from None
    except Exception as error:
        raise JudgeTestStartupError(
            f"could not compare the judge prompts with Langfuse ({type(error).__name__})"
        ) from None
    if differing_prompt_names:
        raise JudgeTestStartupError(
            "prompt files differ from Langfuse production: "
            f"{', '.join(differing_prompt_names)}. {UPLOAD_OR_USE_LOCAL_PROMPTS}"
        )


def fetch_judge_prompt(
    langfuse_client: JudgeTestLangfuseClient,
    judge_name: ScriptJudgeName,
    prompt_version: int | None,
) -> FetchedPrompt:
    """Exactly ``--prompt-version``, or the ``production`` version."""
    prompt_name = f"{SCRIPT_JUDGES_AGENT_NAME}/{judge_name}"
    prompt_source = LangfusePromptSource(langfuse_client)
    try:
        if prompt_version is None:
            return prompt_source.get(prompt_name)
        return prompt_source.get_version(prompt_name, prompt_version)
    except PromptUnavailableError as unavailable:
        version_wanted = "production" if prompt_version is None else f"version {prompt_version}"
        raise JudgeTestStartupError(
            f"{unavailable.error_detail()}; wanted {version_wanted}"
        ) from None


def find_judges_highest_set_number(
    langfuse_client: JudgeTestLangfuseClient, judge_name: ScriptJudgeName
) -> int:
    """The highest ``set-<n>`` of this judge among every dataset, read page by page and found
    the way the set builder finds it (``judge_test_set.find_highest_set_number``)."""
    dataset_names: list[str] = []
    page_number = 1
    try:
        while True:
            listing_page = langfuse_client.api.datasets.list(
                page=page_number, limit=DATASETS_PER_LISTING_PAGE
            )
            dataset_names.extend(dataset.name for dataset in listing_page.data)
            if page_number >= listing_page.meta.total_pages or not listing_page.data:
                break
            page_number += 1
    except Exception as error:
        raise JudgeTestStartupError(
            f"could not list the Langfuse datasets ({type(error).__name__})"
        ) from None
    highest_set_number = find_highest_set_number(judge_name, dataset_names)
    if highest_set_number == 0:
        raise JudgeTestStartupError(
            f"{judge_name} has no test set yet. Build one with "
            f"`{BUILD_SET_COMMAND.format(judge=judge_name)}`."
        )
    return highest_set_number


def fetch_set_items(langfuse_client: JudgeTestLangfuseClient, set_name: str) -> list[DatasetItem]:
    """The set's dataset items, in set order. Raises when it is missing or empty."""
    try:
        dataset = langfuse_client.get_dataset(set_name)
    except NotFoundError:
        raise JudgeTestStartupError(f"no test set {set_name} in Langfuse") from None
    except Exception as error:
        raise JudgeTestStartupError(
            f"could not read the test set {set_name} ({type(error).__name__})"
        ) from None
    dataset_items = list(dataset.items)
    if not dataset_items:
        raise JudgeTestStartupError(f"the test set {set_name} has no scripts")
    return dataset_items


def read_project_id(langfuse_client: JudgeTestLangfuseClient) -> str:
    """The ID of the project the Langfuse keys belong to, which every trace link needs."""
    try:
        projects = langfuse_client.api.projects.get().data
    except Exception as error:
        raise JudgeTestStartupError(
            f"could not read the Langfuse project ({type(error).__name__})"
        ) from None
    if not projects:
        raise JudgeTestStartupError("the Langfuse keys belong to no project")
    return projects[0].id


def make_langfuse_trace_url_builder(
    langfuse_base_url: str, project_id: str
) -> LangfuseTraceUrlBuilder:
    """``{base URL}/project/{project ID}/traces/{trace ID}``, as the review page builds it."""
    base_url = langfuse_base_url.rstrip("/")

    def langfuse_trace_url_for(trace_id: str) -> str:
        return f"{base_url}/project/{project_id}/traces/{trace_id}"

    return langfuse_trace_url_for


# --- the run --------------------------------------------------------------------------------------


def build_run_metadata(
    judge_name: ScriptJudgeName,
    judge_pins: Pins,
    prompt: FetchedPrompt,
    set_name: str,
    local_prompt_run_metadata: Mapping[str, str],
) -> dict[str, str]:
    """What this run tested, so two runs can be compared knowing what changed. Langfuse wants
    string values in run metadata."""
    judge_pin = judge_pins.steps[JUDGE_STEP_BY_JUDGE_NAME[judge_name]]
    return {
        "judge": judge_name,
        "prompt": f"{prompt.name} v{prompt.version}",
        "prompt_version": str(prompt.version),
        "model": judge_pin.model,
        "provider": judge_pin.provider,
        "set": set_name,
        **local_prompt_run_metadata,
    }


@dataclass(frozen=True)
class FinishedJudgeTestRun:
    """One finished experiment: every set item with the judge's result, and the run's link."""

    judged_set_items: list[JudgedSetItem]
    run_link: str


def run_judge_once_on_the_set(
    connections: JudgeTestConnections,
    judge_name: ScriptJudgeName,
    ready_test: ReadyJudgeTest,
    *,
    run_name: str,
    run_description: str,
    run_metadata: dict[str, str],
) -> FinishedJudgeTestRun:
    """Run the judge on every script of the set as one experiment, with its item and run
    scores, and pair each set item with the judge's result."""
    # The client's run_experiment with the set's own items, which links the run to the set.
    finished_experiment = connections.langfuse_client.run_experiment(
        name=run_name,
        description=run_description,
        data=ready_test.dataset_items,
        task=build_judge_task(
            judge_name, llm_client=connections.llm_client, prompt=ready_test.prompt
        ),
        evaluators=[evaluate_verdict_and_agreement],
        run_evaluators=[evaluate_fails_caught_and_passes_kept],
        max_concurrency=MAX_SCRIPTS_JUDGED_AT_ONCE,
        metadata=run_metadata,
    )
    outputs_by_item_id: dict[str, object] = {}
    for item_result in finished_experiment.item_results:
        if isinstance(item_result.item, DatasetItem):
            outputs_by_item_id[item_result.item.id] = item_result.output
    return FinishedJudgeTestRun(
        judged_set_items=pair_set_items_with_outputs(ready_test.set_items, outputs_by_item_id),
        run_link=finished_experiment.experiment_url or finished_experiment.run_name,
    )


def describe_judge_test_run(
    judge_name: ScriptJudgeName, ready_test: ReadyJudgeTest, run_metadata: dict[str, str]
) -> JudgeTestRunDescription:
    return JudgeTestRunDescription(
        judge_name=judge_name,
        prompt_version=ready_test.prompt.version,
        model=run_metadata["model"],
        set_name=ready_test.set_name,
        set_number=ready_test.set_number,
    )


def run_judge_test_and_print_report(
    connections: JudgeTestConnections,
    options: JudgeTestOptions,
    judge_pins: Pins,
    ready_test: ReadyJudgeTest,
) -> None:
    """Run the judge on every script of the set as one experiment, then print the report."""
    judge_name = options.judge_name
    run_metadata = build_run_metadata(
        judge_name,
        judge_pins,
        ready_test.prompt,
        ready_test.set_name,
        ready_test.local_prompt_run_metadata,
    )
    print(
        f"{ready_test.set_name}: judging {len(ready_test.set_items)} scripts as "
        f"'{options.run_name}' ({run_metadata['prompt']}, {run_metadata['model']})",
        flush=True,
    )
    with metered() as cost_meter:
        finished_run = run_judge_once_on_the_set(
            connections,
            judge_name,
            ready_test,
            run_name=options.run_name,
            run_description=(
                f"Judge test (improving run) of {judge_name} on {ready_test.set_name}"
            ),
            run_metadata=run_metadata,
        )
    report_lines = build_judge_test_report(
        describe_judge_test_run(judge_name, ready_test, run_metadata),
        finished_run.judged_set_items,
        cost_usd=cost_meter.summary()["total"],
        run_link=finished_run.run_link,
        langfuse_trace_url_for=ready_test.langfuse_trace_url_for,
    )
    print()
    print("\n".join(report_lines))


# --- the final check ------------------------------------------------------------------------------


class FinalCheckStoppedError(Exception):
    """A run of the final check raised: the check has no verdict. Holds only the error's type
    name, since its message could hold a key or a response body."""

    def __init__(self, runs_finished: int, run_count: int, error_type_name: str) -> None:
        super().__init__(f"{runs_finished} of {run_count} runs finished ({error_type_name})")
        self.runs_finished = runs_finished
        self.run_count = run_count
        self.error_type_name = error_type_name


def run_final_check_and_print_report(
    connections: JudgeTestConnections,
    options: JudgeTestOptions,
    judge_pins: Pins,
    ready_test: ReadyJudgeTest,
) -> int:
    """Run the judge ``SCRIPT_JUDGE_FINAL_CHECK_RUNS`` times on the set, one experiment after
    another, then print the final report. Returns 0 when trusted, 3 when not (or only on few
    fails); raises ``FinalCheckStoppedError`` when a run raises."""
    judge_name = options.judge_name
    run_count = SCRIPT_JUDGE_FINAL_CHECK_RUNS
    improving_run_metadata = build_run_metadata(
        judge_name,
        judge_pins,
        ready_test.prompt,
        ready_test.set_name,
        ready_test.local_prompt_run_metadata,
    )
    print(
        f"{ready_test.set_name}: final check, judging {len(ready_test.set_items)} scripts "
        f"{run_count} times as '{options.run_name}' "
        f"({improving_run_metadata['prompt']}, {improving_run_metadata['model']})",
        flush=True,
    )
    finished_runs: list[FinishedJudgeTestRun] = []
    with metered() as cost_meter:
        for run_number in range(1, run_count + 1):
            run_position = f"{run_number} of {run_count}"
            try:
                finished_run = run_judge_once_on_the_set(
                    connections,
                    judge_name,
                    ready_test,
                    run_name=f"{options.run_name} final {run_position}",
                    run_description=(
                        f"Judge test (final check run {run_position}) of {judge_name} "
                        f"on {ready_test.set_name}"
                    ),
                    run_metadata={
                        **improving_run_metadata,
                        "final_check": options.run_name,
                        "final_check_run": run_position,
                    },
                )
            except Exception as error:
                raise FinalCheckStoppedError(
                    len(finished_runs), run_count, type(error).__name__
                ) from None
            finished_runs.append(finished_run)
            print(f"Run {run_position} done", flush=True)
    final_check_result = check_final_runs(
        ready_test.set_items, [finished_run.judged_set_items for finished_run in finished_runs]
    )
    judge_pin = judge_pins.steps[JUDGE_STEP_BY_JUDGE_NAME[judge_name]]
    report_lines = build_final_check_report(
        FinalCheckDescription(
            run_description=describe_judge_test_run(judge_name, ready_test, improving_run_metadata),
            reasoning_effort=judge_pin.reasoning_effort,
        ),
        final_check_result,
        cost_usd=cost_meter.summary()["total"],
        run_links=[finished_run.run_link for finished_run in finished_runs],
        langfuse_trace_url_for=ready_test.langfuse_trace_url_for,
    )
    print()
    print("\n".join(report_lines))
    return 0 if final_check_result.is_trusted else 3


if __name__ == "__main__":
    sys.exit(main())
