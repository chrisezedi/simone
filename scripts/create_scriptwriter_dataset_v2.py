"""Create scriptwriter/v2/dev: the v1 briefs without the facts the owner graded false (ADR 0023).

    uv run --env-file .env python -m scripts.create_scriptwriter_dataset_v2           (dry run)
    uv run --env-file .env python -m scripts.create_scriptwriter_dataset_v2 --apply   (writes)

    --apply   create the dataset (if it doesn't exist yet) and write its items

Without --apply it only reads v1 and prints, for each brief, what would be removed: the facts,
and the summary, angle, key points, caveats and sources that cited them (the gate's rule,
``agents.scriptwriter.dataset_v2``). Every new brief is checked with the scriptwriter's own input
builder first; if any fails, nothing is written.

With --apply it creates the dataset if needed and writes every item under a fixed ID
("scriptwriter-v2-<brief id>"), so running it again updates the same items instead of adding
copies. Items are written oldest first: Langfuse lists a dataset's newest items first, so this
keeps v1's brief order, which the owner's notes and grades refer to by number. After writing,
it reads v2 back and checks its order matches v1's.

Exit codes: 0 done, 1 bad arguments, 2 couldn't start (settings, Langfuse, v1 missing, or a
brief that can't be built), couldn't finish writing (running it again is safe), or v2's order
differs from v1's.
"""

import argparse
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from langfuse import Langfuse
from langfuse.api import DatasetItem, NotFoundError

from agents.scriptwriter.dataset_v2 import (
    V1_ITEM_ID_PREFIX,
    V2_ITEM_ID_PREFIX,
    DatasetV2BuildError,
    DatasetV2Item,
    build_dataset_v2_item,
)
from agents.scriptwriter.run_on_dataset import (
    SCRIPTWRITER_HISTORY_DATASET_NAMES,
    SCRIPTWRITER_RUN_DATASET_NAME,
)
from core.config import (
    ConfigError,
    load_settings_from_env,
    require_langfuse_keys,
)

V1_DATASET_NAME = SCRIPTWRITER_HISTORY_DATASET_NAMES[0]
V2_DATASET_NAME = SCRIPTWRITER_RUN_DATASET_NAME
V2_DATASET_DESCRIPTION = (
    "The scriptwriter's 15 briefs from scriptwriter/v1/dev, without the facts the owner graded "
    "false (removed by the gate's rule). New scriptwriter runs use this dataset."
)
LANGFUSE_TIMEOUT_SECONDS = 30


# --- the parts of the Langfuse client this command uses -------------------------------------------


class DatasetWithItems(Protocol):
    @property
    def items(self) -> Sequence[DatasetItem]: ...


class DatasetLangfuseClient(Protocol):
    """The part of the ``Langfuse`` client used here (tests pass a fake)."""

    def get_dataset(self, name: str) -> DatasetWithItems: ...

    def create_dataset(self, *, name: str, description: str | None) -> object: ...

    def create_dataset_item(
        self, *, dataset_name: str, input: object, metadata: object, id: str | None
    ) -> object: ...


class CouldNotStartError(Exception):
    """Something stops the command before anything is written; the message is safe to print."""


class ArgumentsStopTheCommandError(Exception):
    """--help was printed, or the arguments were bad: the command ends with ``exit_code``."""

    def __init__(self, exit_code: int) -> None:
        super().__init__(exit_code)
        self.exit_code = exit_code


@dataclass(frozen=True)
class CommandLineArguments:
    should_write: bool  # --apply


def connect_to_langfuse() -> DatasetLangfuseClient:
    """Read the settings and build the Langfuse client. Makes no network call."""
    keys = require_langfuse_keys(load_settings_from_env())
    return Langfuse(
        public_key=keys.public_key,
        secret_key=keys.secret_key,
        base_url=keys.base_url,
        # Datasets are written through the API, which works without tracing.
        tracing_enabled=False,
        timeout=LANGFUSE_TIMEOUT_SECONDS,
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    connect: Callable[[], DatasetLangfuseClient] = connect_to_langfuse,
) -> int:
    """Run the command and return its exit code (see the module docstring)."""
    try:
        command_line_arguments = parse_command_line(argv)
    except ArgumentsStopTheCommandError as arguments_stop:
        return arguments_stop.exit_code
    try:
        langfuse_client = connect()
        v1_items = read_v1_items(langfuse_client)
        v2_items = build_every_v2_item(v1_items)
    except (ConfigError, CouldNotStartError, DatasetV2BuildError) as known_error:
        # These messages are ours and hold no key or response body.
        print(f"Couldn't start: {known_error}")
        return 2
    except Exception as error:
        print(f"Couldn't start: Langfuse or unexpected error ({type(error).__name__})")
        return 2
    print_what_would_change(v2_items)
    if not command_line_arguments.should_write:
        print(f"Dry run: nothing was written. Run again with --apply to create {V2_DATASET_NAME}.")
        return 0
    try:
        write_v2_dataset(langfuse_client, v2_items)
        is_order_the_same = check_v2_order_matches_v1(langfuse_client, v1_items)
    except Exception as error:
        print(
            f"Couldn't finish writing {V2_DATASET_NAME}: Langfuse or unexpected error "
            f"({type(error).__name__}). Items have fixed IDs, so running it again is safe."
        )
        return 2
    return 0 if is_order_the_same else 2


def parse_command_line(argv: Sequence[str] | None) -> CommandLineArguments:
    """Read --apply. Raises ``ArgumentsStopTheCommandError`` after --help or for bad arguments."""
    parser = argparse.ArgumentParser(
        description=f"Create {V2_DATASET_NAME} from {V1_DATASET_NAME} (dry run unless --apply)."
    )
    parser.add_argument("--apply", action="store_true", help="create the dataset and its items")
    try:
        parsed_arguments = parser.parse_args(argv)
    except SystemExit as argparse_stop:
        # argparse ends the program itself (0 after --help, 2 for a bad argument); catching it
        # lets main return its own exit code, and lets tests call main.
        if argparse_stop.code == 0:
            raise ArgumentsStopTheCommandError(0) from None
        raise ArgumentsStopTheCommandError(1) from None
    should_write: bool = parsed_arguments.apply
    return CommandLineArguments(should_write=should_write)


# --- reading and building -------------------------------------------------------------------------


def read_v1_items(langfuse_client: DatasetLangfuseClient) -> list[DatasetItem]:
    """v1's items, in the order Langfuse lists them."""
    try:
        v1_dataset = langfuse_client.get_dataset(V1_DATASET_NAME)
    except NotFoundError:
        raise CouldNotStartError(f"dataset {V1_DATASET_NAME} not found in Langfuse") from None
    v1_items = list(v1_dataset.items)
    print(f"Read {len(v1_items)} briefs from {V1_DATASET_NAME}")
    return v1_items


def build_every_v2_item(v1_items: list[DatasetItem]) -> list[DatasetV2Item]:
    """One v2 item per v1 item, in the same order. Raises ``DatasetV2BuildError`` at the first
    brief that can't be built, before anything is written."""
    v2_items: list[DatasetV2Item] = []
    for v1_item in v1_items:
        v2_items.append(build_dataset_v2_item(v1_item))
    return v2_items


# --- what is printed ------------------------------------------------------------------------------


def print_what_would_change(v2_items: list[DatasetV2Item]) -> None:
    """One line per brief that loses something, then how many briefs stay as they are."""
    unchanged_count = 0
    for v2_item in v2_items:
        if v2_item.removed_parts.is_empty:
            unchanged_count += 1
            continue
        print(f"  {v2_item.topic}: {describe_removed_parts(v2_item)}")
        for caveat_text in v2_item.removed_parts.caveat_texts:
            print(f"      removed caveat: {caveat_text}")
    brief_or_briefs = "brief" if unchanged_count == 1 else "briefs"
    print(f"  {unchanged_count} other {brief_or_briefs}: nothing to remove")


def describe_removed_parts(v2_item: DatasetV2Item) -> str:
    """For example "removes facts C16, C18; the summary; key points K3"."""
    removed_parts = v2_item.removed_parts
    fact_or_facts = "fact" if len(removed_parts.fact_ids) == 1 else "facts"
    descriptions = [f"removes {fact_or_facts} {', '.join(removed_parts.fact_ids)}"]
    if removed_parts.was_summary_removed:
        descriptions.append("the summary")
    if removed_parts.was_angle_removed:
        descriptions.append("the angle")
    if removed_parts.was_answer_removed:
        descriptions.append("the answer")
    if removed_parts.key_point_ids:
        descriptions.append(f"key points {', '.join(removed_parts.key_point_ids)}")
    if removed_parts.caveat_texts:
        descriptions.append(f"{len(removed_parts.caveat_texts)} caveat(s)")
    if removed_parts.source_ids:
        descriptions.append(f"sources {', '.join(removed_parts.source_ids)}")
    return "; ".join(descriptions)


# --- writing --------------------------------------------------------------------------------------


def write_v2_dataset(langfuse_client: DatasetLangfuseClient, v2_items: list[DatasetV2Item]) -> None:
    """Create the dataset if it doesn't exist yet, then write every item, oldest first."""
    try:
        langfuse_client.get_dataset(V2_DATASET_NAME)
        print(f"{V2_DATASET_NAME} already exists; its items are updated by ID")
    except NotFoundError:
        langfuse_client.create_dataset(name=V2_DATASET_NAME, description=V2_DATASET_DESCRIPTION)
        print(f"Created dataset {V2_DATASET_NAME}")
    # Langfuse lists the newest item first, so the last one written is listed first.
    for v2_item in reversed(v2_items):
        langfuse_client.create_dataset_item(
            dataset_name=V2_DATASET_NAME,
            input=v2_item.brief,
            metadata=v2_item.metadata,
            id=v2_item.item_id,
        )
    print(f"Wrote {len(v2_items)} items to {V2_DATASET_NAME}")


def check_v2_order_matches_v1(
    langfuse_client: DatasetLangfuseClient, v1_items: list[DatasetItem]
) -> bool:
    """Read v2 back and say whether it lists its briefs in v1's order (by brief ID)."""
    v1_brief_ids = [read_brief_id(v1_item.id) for v1_item in v1_items]
    v2_dataset = langfuse_client.get_dataset(V2_DATASET_NAME)
    v2_brief_ids = [read_brief_id(v2_item.id) for v2_item in v2_dataset.items]
    if v2_brief_ids == v1_brief_ids:
        print("v2 lists its briefs in the same order as v1")
        return True
    print("v2's brief order differs from v1's, so its brief numbers won't match v1's:")
    print(f"  v1: {', '.join(v1_brief_ids)}")
    print(f"  v2: {', '.join(v2_brief_ids)}")
    return False


def read_brief_id(dataset_item_id: str) -> str:
    """The Simone brief ID at the end of a dataset item ID: "scriptwriter-v2-b_01M8…" gives
    "b_01M8…"."""
    return dataset_item_id.removeprefix(V1_ITEM_ID_PREFIX).removeprefix(V2_ITEM_ID_PREFIX)


if __name__ == "__main__":
    sys.exit(main())
