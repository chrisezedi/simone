"""Upload the stress topics to simone/scriptwriter-stress-test, the dataset Simone's stress run
reads (ADR 0026).

    uv run --env-file .env python -m scripts.upload_scriptwriter_stress_topics           (dry run)
    uv run --env-file .env python -m scripts.upload_scriptwriter_stress_topics --apply   (writes)

    --apply        create the dataset (if it doesn't exist yet) and write its items
    --file PATH    the topics file (default docs/dataset/scriptwriter-stress-test-topics.json)

Without --apply it only reads and checks the topics file, then prints each kind's topics with
the item ID each would get. It doesn't connect to Langfuse.

With --apply it creates the dataset if needed and writes one item per topic under a fixed ID
("stress-r<round>-<slug>"), so running it again updates the same items instead of adding
copies. Each item's input is {"topic": ...}, the shape Simone's experiment task reads. Items
are written oldest first: Langfuse lists a dataset's newest items first, so this keeps the
file's order. After writing, it reads the dataset back and checks that order.

Exit codes: 0 done, 1 bad arguments, 2 couldn't start (a bad topics file, settings or
Langfuse), couldn't finish writing (running it again is safe), or the dataset's order differs
from the file's.
"""

import argparse
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from langfuse import Langfuse
from langfuse.api import DatasetItem, NotFoundError

from agents.research.evals.datasets import (
    STRESS_TEST_DATASET_NAME as SIMONE_STRESS_TEST_DATASET_NAME,
)
from agents.scriptwriter.stress_topics import (
    ALL_STRESS_TOPIC_KINDS,
    StressTopicsFile,
    StressTopicsFileError,
    load_stress_topics_file,
    make_stress_item_id,
)
from core.config import (
    ConfigError,
    load_settings_from_env,
    require_langfuse_keys,
)

DEFAULT_STRESS_TOPICS_FILE = Path("docs/dataset/scriptwriter-stress-test-topics.json")
STRESS_DATASET_DESCRIPTION = (
    "Hard topics chosen to push the scriptwriter's 'easy to understand' and grounding, two per "
    "kind of difficulty. Simone researches them; the briefs that pass the gate become "
    "scriptwriter/stress-test."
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


class ArgumentsStopTheCommandError(Exception):
    """--help was printed, or the arguments were bad: the command ends with ``exit_code``."""

    def __init__(self, exit_code: int) -> None:
        super().__init__(exit_code)
        self.exit_code = exit_code


@dataclass(frozen=True)
class CommandLineArguments:
    should_write: bool  # --apply
    stress_topics_file_path: Path  # --file


@dataclass(frozen=True)
class StressDatasetItem:
    """One topic as it is written to Langfuse."""

    item_id: str
    topic: str
    kind: str
    input: dict[str, str]
    metadata: dict[str, str | int]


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
        stress_topics_file = load_stress_topics_file(command_line_arguments.stress_topics_file_path)
    except StressTopicsFileError as file_error:
        # The loader's messages are ours and name the problem.
        print(f"Couldn't start: {file_error}")
        return 2
    stress_dataset_items = build_every_stress_dataset_item(stress_topics_file)
    print_topics_by_kind(stress_dataset_items)
    if not command_line_arguments.should_write:
        print(
            "Dry run: nothing was written. Run again with --apply to upload them to "
            f"{SIMONE_STRESS_TEST_DATASET_NAME}."
        )
        return 0
    try:
        langfuse_client = connect()
    except ConfigError as config_error:
        # Our own message: it names the missing setting, never its value.
        print(f"Couldn't start: {config_error}")
        return 2
    except Exception as error:
        print(f"Couldn't start: Langfuse or unexpected error ({type(error).__name__})")
        return 2
    try:
        write_stress_dataset(langfuse_client, stress_dataset_items)
        is_order_the_same = check_dataset_order_matches_file(langfuse_client, stress_dataset_items)
    except Exception as error:
        print(
            f"Couldn't finish writing {SIMONE_STRESS_TEST_DATASET_NAME}: Langfuse or unexpected "
            f"error ({type(error).__name__}). Items have fixed IDs, so running it again is safe."
        )
        return 2
    return 0 if is_order_the_same else 2


def parse_command_line(argv: Sequence[str] | None) -> CommandLineArguments:
    """Read --apply and --file. Raises ``ArgumentsStopTheCommandError`` after --help or for bad
    arguments."""
    parser = argparse.ArgumentParser(
        description=(
            f"Upload the stress topics to {SIMONE_STRESS_TEST_DATASET_NAME} (dry run unless "
            "--apply)."
        )
    )
    parser.add_argument("--apply", action="store_true", help="create the dataset and its items")
    parser.add_argument(
        "--file",
        type=Path,
        default=DEFAULT_STRESS_TOPICS_FILE,
        help=f"the topics file (default {DEFAULT_STRESS_TOPICS_FILE})",
    )
    try:
        parsed_arguments = parser.parse_args(argv)
    except SystemExit as argparse_stop:
        # argparse ends the program itself (0 after --help, 2 for a bad argument); catching it
        # lets main return its own exit code, and lets tests call main.
        if argparse_stop.code == 0:
            raise ArgumentsStopTheCommandError(0) from None
        raise ArgumentsStopTheCommandError(1) from None
    should_write: bool = parsed_arguments.apply
    stress_topics_file_path: Path = parsed_arguments.file
    return CommandLineArguments(
        should_write=should_write, stress_topics_file_path=stress_topics_file_path
    )


# --- building -------------------------------------------------------------------------------------


def build_every_stress_dataset_item(
    stress_topics_file: StressTopicsFile,
) -> list[StressDatasetItem]:
    """One item per topic, in file order."""
    return [
        StressDatasetItem(
            item_id=make_stress_item_id(stress_topics_file.round, stress_topic.topic),
            topic=stress_topic.topic,
            kind=stress_topic.kind,
            input={"topic": stress_topic.topic},
            metadata={
                "kind": stress_topic.kind,
                "round": stress_topics_file.round,
                "topic_type": stress_topic.topic_type,
            },
        )
        for stress_topic in stress_topics_file.topics
    ]


# --- what is printed ------------------------------------------------------------------------------


def print_topics_by_kind(stress_dataset_items: list[StressDatasetItem]) -> None:
    """Each kind, then its topics with the item ID each gets, then how many topics in all."""
    for kind in ALL_STRESS_TOPIC_KINDS:
        print(kind)
        for stress_dataset_item in stress_dataset_items:
            if stress_dataset_item.kind == kind:
                print(f"  {stress_dataset_item.topic}    {stress_dataset_item.item_id}")
    print(f"{len(stress_dataset_items)} topics")


# --- writing --------------------------------------------------------------------------------------


def write_stress_dataset(
    langfuse_client: DatasetLangfuseClient, stress_dataset_items: list[StressDatasetItem]
) -> None:
    """Create the dataset if it doesn't exist yet, then write every item, oldest first."""
    try:
        langfuse_client.get_dataset(SIMONE_STRESS_TEST_DATASET_NAME)
        print(f"{SIMONE_STRESS_TEST_DATASET_NAME} already exists; its items are updated by ID")
    except NotFoundError:
        langfuse_client.create_dataset(
            name=SIMONE_STRESS_TEST_DATASET_NAME, description=STRESS_DATASET_DESCRIPTION
        )
        print(f"Created dataset {SIMONE_STRESS_TEST_DATASET_NAME}")
    # Langfuse lists the newest item first, so the last one written is listed first.
    for stress_dataset_item in reversed(stress_dataset_items):
        langfuse_client.create_dataset_item(
            dataset_name=SIMONE_STRESS_TEST_DATASET_NAME,
            input=stress_dataset_item.input,
            metadata=stress_dataset_item.metadata,
            id=stress_dataset_item.item_id,
        )
    print(f"Wrote {len(stress_dataset_items)} items to {SIMONE_STRESS_TEST_DATASET_NAME}")


def check_dataset_order_matches_file(
    langfuse_client: DatasetLangfuseClient, stress_dataset_items: list[StressDatasetItem]
) -> bool:
    """Read the dataset back and say whether it lists this file's topics in file order.

    Items not from this file (for example another round's) are left out of the comparison.
    """
    file_item_ids = [stress_dataset_item.item_id for stress_dataset_item in stress_dataset_items]
    stress_dataset = langfuse_client.get_dataset(SIMONE_STRESS_TEST_DATASET_NAME)
    listed_item_ids = [
        listed_item.id for listed_item in stress_dataset.items if listed_item.id in file_item_ids
    ]
    if listed_item_ids == file_item_ids:
        print(f"{SIMONE_STRESS_TEST_DATASET_NAME} lists the topics in the same order as the file")
        return True
    print(f"{SIMONE_STRESS_TEST_DATASET_NAME}'s topic order differs from the file's:")
    print(f"  file:     {', '.join(file_item_ids)}")
    print(f"  Langfuse: {', '.join(listed_item_ids)}")
    return False


if __name__ == "__main__":
    sys.exit(main())
