"""Read one scriptwriter run back from Langfuse, for the review page.

Where it sits in the flow: brief → model input → script → storyboard markdown → Langfuse →
**review page** (this module reads the run; ``review_page_layout`` arranges it; the HTML comes
last).

Langfuse's words, as used here: a scriptwriter *run* is what Langfuse calls an *experiment*.
It has one *experiment item* per brief it was given, and each experiment item comes from one
*dataset item* of the scriptwriter's dataset.

``find_scriptwriter_run`` finds the run by its full name or by its label, and
``read_reviewed_briefs`` reads each of its experiment items into a ``ReviewedBrief``: the brief
as the run saw it, the script (or why there is none), the trace ID, the cost and the fact-ID
lists the judges and the owner left in the dataset item's metadata.

What Langfuse sends back, and why this module reads it the way it does:
- Langfuse adds `` - <timestamp>`` to every run name, and a label can be used again, so a label
  picks the newest run with that label. Only runs on the scriptwriter's dataset are looked at.
- An experiment item's input and output are usually JSON strings, but may be JSON data.
- Metadata values are strings: the cost is ``"0.0241386"`` and a list of fact IDs is JSON text
  such as ``'["C13","C58"]'``. A real list is accepted too. Live briefs have no
  ``facts_removed_by_judges`` or ``facts_graded_false_by_owner`` keys at all.
- A broken experiment item must never stop the page, so it becomes a ``ReviewedBrief`` that says
  what couldn't be read.
- Older scripts lack the fields added later (version 2 added hook options, an answer and a
  narration; version 3 a hook choice reason, a closing line and hard words), so a saved
  script is read with ``SavedScript``, not the ``ScriptForm`` the model fills in (see
  ``SavedScript`` for why).
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, Protocol

from langfuse.api import (
    DatasetItem,
    Experiment,
    ExperimentItem,
    ExperimentItemsResponse,
    ExperimentsResponse,
    NotFoundError,
)
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from agents.research.pipeline.schemas import GatedBrief
from agents.scriptwriter.brief_to_model_input import (
    InvalidBriefError,
    UnvalidatedBrief,
    read_topic_or_placeholder,
    validate_brief,
)
from agents.scriptwriter.run_on_dataset import (
    SCRIPTWRITER_HISTORY_DATASET_NAMES,
    SCRIPTWRITER_RUN_DATASET_NAME,
    SCRIPTWRITER_STRESS_TEST_DATASET_NAME,
)
from agents.scriptwriter.script_form import HardWord, ScriptFrame
from agents.scriptwriter.write_script import FailedScriptOutput

# Langfuse requires a lower bound on start time when listing runs and their experiment items,
# and it clips a run's start time to that bound. The first scriptwriter run was on 2026-11-30,
# so starting the search a month earlier finds every run with its real start time.
EARLIEST_SCRIPTWRITER_RUN_START = datetime(2026, 11, 1, tzinfo=UTC)

# Runs are looked for on these datasets: the datasets new runs use first (v2, then the stress
# test), then the older ones.
SCRIPTWRITER_DATASET_NAMES_TO_SEARCH = (
    SCRIPTWRITER_RUN_DATASET_NAME,
    SCRIPTWRITER_STRESS_TEST_DATASET_NAME,
    *SCRIPTWRITER_HISTORY_DATASET_NAMES,
)

# What to fetch of each run: its own metadata holds the model, provider, reasoning effort and
# prompt version.
EXPERIMENT_FIELDS_TO_FETCH = "core,metadata"
# What to fetch of each experiment item: its input (the brief), output (the script) and metadata.
EXPERIMENT_ITEM_FIELDS_TO_FETCH = "core,io,metadata"
# The most Langfuse returns in one response page.
LANGFUSE_PAGE_SIZE = 100

# What Langfuse puts between the label and the timestamp it adds to every run name.
RUN_NAME_TIMESTAMP_SEPARATOR = " - "

# The metadata keys of each experiment item that the review page reads.
COST_USD_KEY = "cost_usd"
FACTS_UNSURE_BY_JUDGES_KEY = "facts_unsure_by_judges"
FACTS_GRADED_FALSE_BY_OWNER_KEY = "facts_graded_false_by_owner"
FACTS_REMOVED_BY_JUDGES_KEY = "facts_removed_by_judges"
# Only in scriptwriter/v2/dev, whose briefs have the owner's false facts taken out (ADR 0023).
FACTS_REMOVED_BY_OWNER_KEY = "facts_removed_by_owner"


class ScriptwriterRunNotFoundError(Exception):
    """No scriptwriter run has the given name or label; the message is safe to print."""


# --- reading a saved script -----------------------------------------------------------------------


class SavedScript(BaseModel):
    """A script as it was saved in Langfuse, by any version of the scriptwriter.

    Why not read it as a ``ScriptForm``: OpenAI strict mode needs every field of the form the
    model fills in to be required, so ``ScriptForm`` must require the hook options, answer and
    narration that version 2 added. Scripts written before version 2 have none of them, and
    would then fail to read. Version 3 added the hook choice reason, the closing line and the
    hard words, with the same problem. So the review page reads saved scripts with this model
    instead: the same fields, but any field added after a script was written is None, and the
    page leaves it out. The frames are read with the same ``ScriptFrame`` the model fills in.

    Unknown fields are still refused, as ``ScriptForm`` refuses them, so a script saved by a
    newer version whose fields this page doesn't know is shown as unreadable, not half-shown.
    """

    model_config = ConfigDict(extra="forbid")

    # Added in version 2; None for a script written before it. Not checked for three options:
    # the page shows what was saved.
    hook_options: list[str] | None = None
    chosen_hook: str | None = None
    answer: str | None = None
    narration: str | None = None
    # Added in version 3; None for a script written before it.
    hook_choice_reason: str | None = None
    closing_line: str | None = None
    hard_words: list[HardWord] | None = None
    # In every version.
    message: str
    arc: str
    frames: list[ScriptFrame] = Field(min_length=1)


class SavedScriptOutput(BaseModel):
    """A saved output whose script was written: like ``write_script.ScriptOutput``, but its
    script is read as a ``SavedScript``, so a script from before version 2 can be read too."""

    status: Literal["ok"] = "ok"
    script: SavedScript
    storyboard_markdown: str


# What a dataset item's saved output is read as: a script, or why there is none.
SavedOutputForDatasetItem = SavedScriptOutput | FailedScriptOutput

SAVED_OUTPUT_VALIDATOR: TypeAdapter[SavedOutputForDatasetItem] = TypeAdapter(
    SavedOutputForDatasetItem
)
FACT_IDS_VALIDATOR: TypeAdapter[list[str]] = TypeAdapter(list[str])


# --- the parts of the Langfuse client the review page uses ----------------------------------------


class ScriptwriterDatasetForReview(Protocol):
    """The part of Langfuse's ``DatasetClient`` used here: its ID and its items, in order."""

    @property
    def id(self) -> str: ...
    @property
    def items(self) -> Sequence[DatasetItem]: ...


class LangfuseExperimentsApi(Protocol):
    """The two read-only calls of Langfuse's ``api.experiments`` used here."""

    def list(
        self,
        *,
        from_start_time: datetime,
        fields: str | None,
        limit: int | None,
        cursor: str | None,
        dataset_id: str | None,
    ) -> ExperimentsResponse: ...

    def list_items(
        self,
        *,
        from_start_time: datetime,
        fields: str | None,
        limit: int | None,
        cursor: str | None,
        experiment_id: str | None,
    ) -> ExperimentItemsResponse: ...


class LangfuseApiWithExperiments(Protocol):
    """The part of the Langfuse client's ``api`` used here: only ``experiments``."""

    @property
    def experiments(self) -> LangfuseExperimentsApi: ...


class ReviewPageLangfuseClient(Protocol):
    """The part of the ``Langfuse`` client the review page uses (tests pass a fake)."""

    @property
    def api(self) -> LangfuseApiWithExperiments: ...

    def get_dataset(self, name: str) -> ScriptwriterDatasetForReview: ...


# --- what this module returns ---------------------------------------------------------------------


@dataclass(frozen=True)
class ScriptwriterRunDetails:
    """What the top of the review page says about the run. Any detail not recorded is None."""

    run_name: str  # the full name, with the timestamp Langfuse adds
    started_at: datetime
    model: str | None
    provider: str | None
    reasoning_effort: str | None
    prompt_name_and_version: str | None  # e.g. "scriptwriter/write_script v1"


@dataclass(frozen=True)
class ScriptwriterRun:
    """One run found in Langfuse: what ``read_reviewed_briefs`` needs to read its briefs.

    ``dataset_item_ids_in_order`` is the dataset as it is now, so the briefs can be shown in
    dataset order and the page can say how many of the dataset's briefs the run has.
    """

    experiment_id: str
    details: ScriptwriterRunDetails
    dataset_item_ids_in_order: tuple[str, ...]


@dataclass(frozen=True)
class ReviewedBrief:
    """One experiment item of the run, read back: the brief, its script, and its marks."""

    topic: str  # brief_to_model_input.UNREADABLE_TOPIC when the input can't be read
    brief: GatedBrief | None  # None when the input can't be read
    script: SavedScript | None  # None for a failed brief
    storyboard_markdown: str | None
    error_detail: str | None  # why there is no script, or what couldn't be read
    trace_id: str | None
    cost_usd: float | None  # None when the cost is unknown (not recorded, or not a number)
    fact_ids_unsure_by_judges: list[str]
    fact_ids_graded_false_by_owner: list[str]
    fact_ids_removed_by_judges: list[str]
    fact_ids_removed_by_owner: list[str]  # v2 briefs only; empty for v1 and live briefs


# --- finding the run ------------------------------------------------------------------------------


@dataclass(frozen=True)
class ExperimentOnDataset:
    """A run found on one of the scriptwriter's datasets, with that dataset."""

    experiment: Experiment
    dataset: ScriptwriterDatasetForReview


def find_scriptwriter_run(
    langfuse_client: ReviewPageLangfuseClient, run_name_or_label: str
) -> ScriptwriterRun:
    """The run with this full name, or the newest run with this label.

    Runs are looked for on the run dataset (v2), the stress-test dataset and the history datasets
    (v1), so runs on any of them, and older runs, are found. A dataset that doesn't exist yet is
    skipped. The briefs' order comes from the found run's own dataset.
    Raises ``ScriptwriterRunNotFoundError`` when there is none.
    """
    matching_runs: list[ExperimentOnDataset] = []
    for dataset in list_existing_scriptwriter_datasets(langfuse_client):
        for experiment in find_experiments_named(langfuse_client, dataset.id, run_name_or_label):
            matching_runs.append(ExperimentOnDataset(experiment=experiment, dataset=dataset))
    if not matching_runs:
        searched_dataset_names = ", ".join(SCRIPTWRITER_DATASET_NAMES_TO_SEARCH)
        raise ScriptwriterRunNotFoundError(
            f"no scriptwriter run named {run_name_or_label!r} on {searched_dataset_names}"
        )
    # Langfuse lists runs by their latest activity, not by when they started, so the newest
    # run is picked by its start time here.
    newest_run = max(matching_runs, key=lambda run: read_run_start_time(run.experiment))
    return ScriptwriterRun(
        experiment_id=newest_run.experiment.id,
        details=read_run_details(newest_run.experiment),
        dataset_item_ids_in_order=list_dataset_item_ids(newest_run.dataset),
    )


def list_existing_scriptwriter_datasets(
    langfuse_client: ReviewPageLangfuseClient,
) -> list[ScriptwriterDatasetForReview]:
    """The datasets of ``SCRIPTWRITER_DATASET_NAMES_TO_SEARCH`` that exist in Langfuse, in that
    order."""
    existing_datasets: list[ScriptwriterDatasetForReview] = []
    for dataset_name in SCRIPTWRITER_DATASET_NAMES_TO_SEARCH:
        try:
            existing_datasets.append(langfuse_client.get_dataset(dataset_name))
        except NotFoundError:
            # Not created yet (v2 or the stress test before its --apply): runs on the others
            # must still be findable.
            continue
    return existing_datasets


def find_experiments_named(
    langfuse_client: ReviewPageLangfuseClient, dataset_id: str, run_name_or_label: str
) -> list[Experiment]:
    """Every run on the dataset with this full name or this label, in the order Langfuse lists
    them."""
    matching_experiments: list[Experiment] = []
    for experiment in list_experiments_on_dataset(langfuse_client, dataset_id):
        if is_run_named(experiment.name, run_name_or_label):
            matching_experiments.append(experiment)
    return matching_experiments


def list_dataset_item_ids(dataset: ScriptwriterDatasetForReview) -> tuple[str, ...]:
    """The IDs of the dataset's items, in the dataset's order."""
    dataset_item_ids: list[str] = []
    for dataset_item in dataset.items:
        dataset_item_ids.append(dataset_item.id)
    return tuple(dataset_item_ids)


def list_experiments_on_dataset(
    langfuse_client: ReviewPageLangfuseClient, dataset_id: str
) -> list[Experiment]:
    """Every run on the dataset, from every page Langfuse returns."""
    experiments: list[Experiment] = []
    cursor: str | None = None
    while True:
        response_page = langfuse_client.api.experiments.list(
            from_start_time=EARLIEST_SCRIPTWRITER_RUN_START,
            fields=EXPERIMENT_FIELDS_TO_FETCH,
            limit=LANGFUSE_PAGE_SIZE,
            cursor=cursor,
            dataset_id=dataset_id,
        )
        for experiment in response_page.data:
            # Langfuse already filters by dataset; checked again so no other run can slip in.
            if experiment.dataset_id == dataset_id:
                experiments.append(experiment)
        cursor = response_page.meta.cursor
        if cursor is None:
            return experiments


def is_run_named(run_name: str, run_name_or_label: str) -> bool:
    """Whether the run has exactly this name, or is this label plus the timestamp Langfuse adds.

    "baseline" matches "baseline - 2026-…", but not "scriptwriter-baseline - 2026-…", and not
    "baseline - v2 - 2026-…" (a run labelled "baseline - v2").
    """
    if run_name == run_name_or_label:
        return True
    return remove_langfuse_timestamp(run_name) == run_name_or_label


def remove_langfuse_timestamp(run_name: str) -> str:
    """The run's label: its name without the `` - <timestamp>`` Langfuse adds.

    Unchanged when the end of the name isn't a timestamp, so a label that has " - " in it is
    kept whole.
    """
    label, separator, possible_timestamp = run_name.rpartition(RUN_NAME_TIMESTAMP_SEPARATOR)
    if not separator:
        return run_name
    try:
        datetime.fromisoformat(possible_timestamp)
    except ValueError:
        return run_name
    return label


def read_run_start_time(experiment: Experiment) -> datetime:
    """When the run started (used to pick the newest run)."""
    return experiment.start_time


def read_run_details(experiment: Experiment) -> ScriptwriterRunDetails:
    """The run's name, start time, and what produced its scripts, from the run's own metadata.

    Every experiment item has the same keys copied in, but the run's metadata is read once with
    the run, and doesn't depend on any experiment item being readable.
    """
    run_metadata = read_metadata(experiment.metadata)
    return ScriptwriterRunDetails(
        run_name=experiment.name,
        started_at=experiment.start_time,
        model=read_metadata_text(run_metadata, "model"),
        provider=read_metadata_text(run_metadata, "provider"),
        reasoning_effort=read_metadata_text(run_metadata, "reasoning_effort"),
        prompt_name_and_version=read_metadata_text(run_metadata, "prompt"),
    )


# --- reading the run's briefs ---------------------------------------------------------------------


def read_reviewed_briefs(
    langfuse_client: ReviewPageLangfuseClient, run: ScriptwriterRun
) -> list[ReviewedBrief]:
    """One ``ReviewedBrief`` per experiment item of the run, in dataset order. Never raises for
    an experiment item it can't read; only a failed Langfuse call raises."""
    experiment_items = list_experiment_items(langfuse_client, run.experiment_id)
    experiment_items_in_dataset_order = sort_in_dataset_order(
        experiment_items, run.dataset_item_ids_in_order
    )
    reviewed_briefs: list[ReviewedBrief] = []
    for experiment_item in experiment_items_in_dataset_order:
        reviewed_briefs.append(read_reviewed_brief(experiment_item))
    return reviewed_briefs


def list_experiment_items(
    langfuse_client: ReviewPageLangfuseClient, experiment_id: str
) -> list[ExperimentItem]:
    """Every experiment item of the run, from every page Langfuse returns."""
    experiment_items: list[ExperimentItem] = []
    cursor: str | None = None
    while True:
        response_page = langfuse_client.api.experiments.list_items(
            from_start_time=EARLIEST_SCRIPTWRITER_RUN_START,
            fields=EXPERIMENT_ITEM_FIELDS_TO_FETCH,
            limit=LANGFUSE_PAGE_SIZE,
            cursor=cursor,
            experiment_id=experiment_id,
        )
        experiment_items.extend(response_page.data)
        cursor = response_page.meta.cursor
        if cursor is None:
            return experiment_items


def sort_in_dataset_order(
    experiment_items: list[ExperimentItem], dataset_item_ids_in_order: tuple[str, ...]
) -> list[ExperimentItem]:
    """The experiment items in the order of their dataset items.

    Langfuse lists them newest first, and the run writes several briefs at once, so their start
    times don't follow the dataset. An experiment item whose dataset item has since left the
    dataset goes last, in start-time order, and is never dropped.
    """
    dataset_position_by_dataset_item_id: dict[str, int] = {}
    for dataset_position, dataset_item_id in enumerate(dataset_item_ids_in_order):
        dataset_position_by_dataset_item_id[dataset_item_id] = dataset_position
    position_after_the_dataset = len(dataset_item_ids_in_order)

    def dataset_position_then_start_time(experiment_item: ExperimentItem) -> tuple[int, datetime]:
        dataset_position = dataset_position_by_dataset_item_id.get(
            read_dataset_item_id(experiment_item), position_after_the_dataset
        )
        return dataset_position, experiment_item.start_time

    return sorted(experiment_items, key=dataset_position_then_start_time)


def read_dataset_item_id(experiment_item: ExperimentItem) -> str:
    """The ID of the dataset item this experiment item ran on.

    For a run on a dataset, Langfuse sets an experiment item's ``experiment_item_id`` to its
    dataset item's ID (the fixtures show both as "scriptwriter-v1-b_…"); the SDK model has no
    separate dataset item ID field.
    """
    return experiment_item.experiment_item_id


def read_reviewed_brief(experiment_item: ExperimentItem) -> ReviewedBrief:
    """Read one experiment item; anything unreadable is described in ``error_detail``."""
    unvalidated_brief: UnvalidatedBrief = experiment_item.input
    brief, brief_problem = read_brief_or_problem(unvalidated_brief)
    script_output = read_script_output(experiment_item.output)
    experiment_item_metadata = read_metadata(experiment_item.metadata)
    script: SavedScript | None = None
    storyboard_markdown: str | None = None
    if isinstance(script_output, SavedScriptOutput):
        script = script_output.script
        storyboard_markdown = script_output.storyboard_markdown
    return ReviewedBrief(
        topic=read_topic_or_placeholder(unvalidated_brief),
        brief=brief,
        script=script,
        storyboard_markdown=storyboard_markdown,
        error_detail=describe_what_went_wrong(brief_problem, script_output),
        trace_id=experiment_item.trace_id,
        cost_usd=read_cost_usd(experiment_item_metadata),
        fact_ids_unsure_by_judges=read_fact_ids(
            experiment_item_metadata, FACTS_UNSURE_BY_JUDGES_KEY
        ),
        fact_ids_graded_false_by_owner=read_fact_ids(
            experiment_item_metadata, FACTS_GRADED_FALSE_BY_OWNER_KEY
        ),
        fact_ids_removed_by_judges=read_fact_ids(
            experiment_item_metadata, FACTS_REMOVED_BY_JUDGES_KEY
        ),
        fact_ids_removed_by_owner=read_fact_ids(
            experiment_item_metadata, FACTS_REMOVED_BY_OWNER_KEY
        ),
    )


def describe_what_went_wrong(
    brief_problem: str | None, script_output: SavedOutputForDatasetItem
) -> str | None:
    """Why the brief or the script can't be shown, both reasons when both apply; None when all
    is well."""
    problems: list[str] = []
    if brief_problem is not None:
        problems.append(brief_problem)
    if isinstance(script_output, FailedScriptOutput):
        problems.append(script_output.error_detail)
    if not problems:
        return None
    return "; ".join(problems)


def read_brief_or_problem(
    unvalidated_brief: UnvalidatedBrief,
) -> tuple[GatedBrief | None, str | None]:
    """The brief, or None and why it can't be read (the reason never repeats the brief's text)."""
    try:
        return validate_brief(unvalidated_brief), None
    except InvalidBriefError as invalid_brief_error:
        return None, str(invalid_brief_error)


def read_script_output(unvalidated_output: object) -> SavedOutputForDatasetItem:
    """The saved output: the script, or why there is none.

    An output that can't be read becomes a ``FailedScriptOutput`` that says so, so the page
    shows it like any other brief without a script.
    """
    if unvalidated_output is None:
        return FailedScriptOutput(error_detail="no script output was saved")
    try:
        if isinstance(unvalidated_output, str):
            return SAVED_OUTPUT_VALIDATOR.validate_json(unvalidated_output)
        return SAVED_OUTPUT_VALIDATOR.validate_python(unvalidated_output)
    except ValidationError as validation_error:
        return FailedScriptOutput(error_detail=describe_unreadable_output(validation_error))


def describe_unreadable_output(validation_error: ValidationError) -> str:
    """A short reason that names where the output is wrong, without repeating the script."""
    problems = validation_error.errors(include_input=False, include_url=False)
    first_problem = problems[0]
    location_parts: list[str] = []
    for location_part in first_problem["loc"]:
        location_parts.append(str(location_part))
    location = ".".join(location_parts)
    if not location:
        # The problem is with the output as a whole, e.g. it isn't JSON at all.
        location = "the output"
    return (
        f"the script output can't be read ({len(problems)} problem(s)); "
        f"first: {location}: {first_problem['msg']}"
    )


# --- reading metadata -----------------------------------------------------------------------------


def read_metadata(unvalidated_metadata: object) -> dict[str, object]:
    """The metadata as a dict with text keys, or an empty one when there is none (or it isn't
    a dict)."""
    if not isinstance(unvalidated_metadata, dict):
        return {}
    metadata: dict[str, object] = {}
    for metadata_key, metadata_value in unvalidated_metadata.items():
        metadata[str(metadata_key)] = metadata_value
    return metadata


def read_metadata_text(metadata: dict[str, object], key: str) -> str | None:
    """The metadata value under this key when it is text; None when it is missing or isn't."""
    metadata_value = metadata.get(key)
    if isinstance(metadata_value, str):
        return metadata_value
    return None


def read_cost_usd(experiment_item_metadata: dict[str, object]) -> float | None:
    """The brief's cost in US dollars, or None (unknown) when it wasn't recorded or isn't a
    number.

    Langfuse stores it as text (``"0.0241386"``); a failed brief has no cost key at all.
    """
    cost_usd = read_number_or_none(experiment_item_metadata.get(COST_USD_KEY))
    if cost_usd is None or not math.isfinite(cost_usd):
        return None
    return cost_usd


def read_number_or_none(possible_number: object) -> float | None:
    """The value as a float when it is a number or text that reads as one; otherwise None."""
    # A bool is an int in Python, but True is not a cost.
    if isinstance(possible_number, bool):
        return None
    if isinstance(possible_number, (int, float)):
        return float(possible_number)
    if isinstance(possible_number, str):
        try:
            return float(possible_number)
        except ValueError:
            return None
    return None


def read_fact_ids(experiment_item_metadata: dict[str, object], key: str) -> list[str]:
    """A list of fact IDs, stored as a list or as JSON text such as ``'["C13","C58"]'``.

    A missing key (live briefs have none of the removed or owner-false lists) is an empty list,
    and so is a value that isn't a list of IDs: the page then shows no marks for it rather than
    failing.
    """
    fact_ids_as_stored = experiment_item_metadata.get(key)
    if fact_ids_as_stored is None:
        return []
    try:
        if isinstance(fact_ids_as_stored, str):
            return FACT_IDS_VALIDATOR.validate_json(fact_ids_as_stored)
        return FACT_IDS_VALIDATOR.validate_python(fact_ids_as_stored)
    except ValidationError:
        return []
