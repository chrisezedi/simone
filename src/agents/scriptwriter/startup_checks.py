"""The checks that run before the scriptwriter writes any script, and stop the run early.

Where it sits in the flow: brief → model input → script → storyboard markdown → **Langfuse**
(these checks run once, before ``run_on_dataset`` starts the Langfuse experiment).

The three checks, in the order the run command makes them:
1. the scriptwriter's prompt files match the ``production`` prompts in Langfuse;
2. those prompts are fetched, once, and the same versions are used for every brief
   (with local prompts on, checks 1 and 2 are replaced by reading the files, once);
3. the chosen dataset exists and isn't empty.
They cost nothing and are the likeliest to fail, so they all run before any paid model call.
The prompt is checked before the dataset is read, so a stale prompt never starts a paid run.

Each check raises ``ScriptwriterStartupError`` with a message that is safe to print.
"""

from dataclasses import dataclass
from pathlib import Path

from langfuse.api import DatasetItem, NotFoundError

from agents.scriptwriter.run_on_dataset import (
    SCRIPTWRITER_RUN_DATASET_NAME,
    SCRIPTWRITER_STRESS_TEST_DATASET_NAME,
    ScriptwriterLangfuseClient,
)
from agents.scriptwriter.script_prompt import ScriptPromptParts, fetch_script_prompt_parts
from core.local_prompt_source import LocalPromptSource
from core.prompt_store import (
    LangfusePromptSource,
    PromptFetcher,
    PromptUnavailableError,
)
from core.prompt_sync import (
    SCRIPTWRITER_AGENT_NAME,
    UPLOAD_OR_USE_LOCAL_PROMPTS,
    PromptSyncError,
    list_agent_prompts_differing_from_production,
)

# How to create each dataset a run can use, for when it's missing (ADR 0023, ADR 0026).
CREATE_RUN_DATASET_COMMAND = (
    "uv run --env-file .env python -m scripts.create_scriptwriter_dataset_v2 --apply"
)
CREATE_STRESS_TEST_DATASET_COMMAND = (
    "uv run --env-file .env python -m scripts.create_scriptwriter_stress_dataset "
    "--run <simone run name> --apply"
)
CREATE_DATASET_COMMAND_BY_DATASET_NAME = {
    SCRIPTWRITER_RUN_DATASET_NAME: CREATE_RUN_DATASET_COMMAND,
    SCRIPTWRITER_STRESS_TEST_DATASET_NAME: CREATE_STRESS_TEST_DATASET_COMMAND,
}


class ScriptwriterStartupError(Exception):
    """Something the run needs is missing or out of date; the message is safe to print."""


def check_scriptwriter_prompt_matches_production(
    prompts_folder: Path, prompt_fetcher: PromptFetcher
) -> None:
    """Stop the run unless every scriptwriter prompt file matches Langfuse ``production``.

    Only the scriptwriter's prompts are checked: an unpushed Simone prompt must not block it.
    """
    try:
        differing_prompt_names = list_agent_prompts_differing_from_production(
            prompts_folder, SCRIPTWRITER_AGENT_NAME, prompt_fetcher
        )
    except PromptSyncError as sync_error:
        # Its message is ours and names the problem, e.g. a missing prompt file.
        raise ScriptwriterStartupError(str(sync_error)) from None
    except Exception as error:
        raise ScriptwriterStartupError(
            f"could not compare the scriptwriter prompt with Langfuse ({type(error).__name__})"
        ) from None
    if differing_prompt_names:
        raise ScriptwriterStartupError(
            "prompt files differ from Langfuse production: "
            f"{', '.join(differing_prompt_names)}. {UPLOAD_OR_USE_LOCAL_PROMPTS}"
        )


def fetch_script_prompt_parts_for_run(prompt_fetcher: PromptFetcher) -> ScriptPromptParts:
    """The ``production`` scriptwriter prompt files, fetched once for the whole run."""
    try:
        return fetch_script_prompt_parts(LangfusePromptSource(prompt_fetcher))
    except PromptUnavailableError as prompt_error:
        raise ScriptwriterStartupError(prompt_error.error_detail()) from None


def fetch_script_prompt_parts_from_files(prompts_folder: Path) -> ScriptPromptParts:
    """The scriptwriter prompt files as they are on this branch, for a run with local prompts."""
    try:
        return fetch_script_prompt_parts(LocalPromptSource(prompts_folder))
    except (PromptSyncError, PromptUnavailableError) as prompt_error:
        raise ScriptwriterStartupError(str(prompt_error)) from None


@dataclass(frozen=True)
class DatasetItemsToRun:
    """The dataset items a run will write scripts for, and how many briefs the dataset has, so a
    trial run on a few briefs can say so ("1 of 15")."""

    items: list[DatasetItem]
    dataset_brief_count: int


def fetch_dataset_items_to_run(
    langfuse_client: ScriptwriterLangfuseClient, dataset_name: str, max_briefs_to_write: int | None
) -> DatasetItemsToRun:
    """The named dataset's items in order: all of them (``None``), or the first
    ``max_briefs_to_write`` for a cheap trial."""
    dataset_items = fetch_dataset_items(langfuse_client, dataset_name)
    items_to_run = dataset_items
    if max_briefs_to_write is not None:
        items_to_run = dataset_items[:max_briefs_to_write]
    return DatasetItemsToRun(items=items_to_run, dataset_brief_count=len(dataset_items))


def fetch_dataset_items(
    langfuse_client: ScriptwriterLangfuseClient, dataset_name: str
) -> list[DatasetItem]:
    """Every dataset item of the named dataset; stops the run if there are none."""
    try:
        dataset = langfuse_client.get_dataset(dataset_name)
    except NotFoundError:
        raise ScriptwriterStartupError(describe_missing_dataset(dataset_name)) from None
    except Exception as error:
        raise ScriptwriterStartupError(
            f"could not fetch dataset {dataset_name} from Langfuse ({type(error).__name__})"
        ) from None
    if not dataset.items:
        raise ScriptwriterStartupError(f"dataset {dataset_name} has no items")
    return list(dataset.items)


def describe_missing_dataset(dataset_name: str) -> str:
    """Say the dataset isn't in Langfuse and, when we know it, the command that creates it."""
    not_found_message = f"dataset {dataset_name} not found in Langfuse."
    create_dataset_command = CREATE_DATASET_COMMAND_BY_DATASET_NAME.get(dataset_name)
    if create_dataset_command is None:
        return not_found_message
    return f"{not_found_message} Create it with `{create_dataset_command}`"
