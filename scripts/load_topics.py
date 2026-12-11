"""Load the test-topics file, split it, and (with ``--upload``) send the sets to Langfuse.

    uv run --env-file .env python -m scripts.load_topics [file.json] [--upload]

Without ``--upload`` it is a dry run: it prints any problems, then the split, and touches
nothing. Exit codes: 0 clean (or uploaded), 1 problems found or upload refused, 2 Langfuse failed.
Needs only the Langfuse keys and base URL, not the OpenRouter, Exa or database settings.
"""

import argparse
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol

from langfuse import Langfuse

from agents.research.evals.datasets import SPLIT_NAMES, DatasetsClient, upload
from agents.research.evals.topics import SEED, load_topics, split
from core.config import ConfigError, EnvName, read_env_value

DEFAULT_FILE = Path("docs/dataset/simone-v1-topics.json")
# Scripts read whole runs (briefs, page text, scores); the SDK default of 5 s times out.
SCRIPT_TIMEOUT_SECONDS = 30
LANGFUSE_VARIABLES: tuple[EnvName, ...] = (
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
    "LANGFUSE_BASE_URL",
)


class UploadClient(DatasetsClient, Protocol):
    def flush(self) -> None: ...


def langfuse_from_env() -> Langfuse:
    """The real Langfuse client, from the three Langfuse variables only."""
    values: dict[str, str] = {}
    for name in LANGFUSE_VARIABLES:
        value = read_env_value(name)
        if value is None:
            raise ConfigError(f"missing required environment variable {name}")
        values[name] = value
    return Langfuse(
        public_key=values["LANGFUSE_PUBLIC_KEY"],
        secret_key=values["LANGFUSE_SECRET_KEY"],
        base_url=values["LANGFUSE_BASE_URL"],
        timeout=SCRIPT_TIMEOUT_SECONDS,
    )


def langfuse_client() -> UploadClient:
    return langfuse_from_env()


def main(
    argv: Sequence[str] | None = None,
    *,
    client_factory: Callable[[], UploadClient] = langfuse_client,
) -> int:
    parser = argparse.ArgumentParser(description="Check, split and upload the test topics.")
    parser.add_argument("file", nargs="?", type=Path, default=DEFAULT_FILE)
    parser.add_argument("--upload", action="store_true", help="send the three sets to Langfuse")
    args = parser.parse_args(argv)
    path: Path = args.file
    send: bool = args.upload

    topics_file, problems = load_topics(path)
    for problem in problems:
        print(f"{problem.severity.upper()} {problem.message}")
    if topics_file is None or problems:
        print(f"{len(problems)} problem(s) found; nothing uploaded.")
        return 1
    try:
        splits = split(topics_file.rows)
    except ValueError as error:
        print(f"ERROR {error}")
        return 1

    for name in SPLIT_NAMES:
        print(f"{name} ({len(splits[name])})")
        for row in splits[name]:
            print(f"  {name:<10}  {row.category:<22}  {row.topic}")
    if not send:
        print("Dry run: nothing uploaded. Add --upload to send to Langfuse.")
        return 0

    try:
        client = client_factory()
        report = upload(
            splits,
            client,
            version=1,
            test_name=topics_file.test_name,
            source_file=str(path),
            seed=SEED,
        )
        client.flush()
    except Exception as error:  # any Langfuse, network or settings failure: stop, don't retry
        print(f"Langfuse failed: {type(error).__name__}: {error} — re-run to finish")
        return 2

    for result in report.datasets:
        reason = f" — {result.reason}" if result.reason else ""
        print(f"{result.name}: {result.outcome} ({result.items} items){reason}")
    if report.refused:
        print("Refused: nothing was written. Use a new version for a changed file.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
