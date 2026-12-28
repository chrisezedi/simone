"""Run Simone on one test-topic set as a Langfuse experiment, to review what it returns.

    uv run --env-file .env python -m scripts.run_experiment <set> [--name X]

``<set>`` is one of dev, validation, heldout or stress-test.

``stress-test`` runs on ``simone/scriptwriter-stress-test``, the scriptwriter's hard topics;
the splits run on ``simone/v1/<split>``.

Before anything runs, Simone's prompt files in ``prompts/`` must match Langfuse ``production``;
if any differ it stops and says what to do. With ``SIMONE_USE_LOCAL_PROMPTS=true`` it runs on the
files as they are on this branch instead, and the run's metadata says so. It never uploads.
Prints one line per finished topic (status, brief id, topic), then the Langfuse experiment link
and a count by status. Each brief is also saved in Postgres with ``origin = experiment``.
Exit codes: 0 the run finished (failed briefs are results), 1 bad arguments, 2 couldn't start
(settings missing, database unreachable, Langfuse unreachable, dataset missing, or prompt files
that differ from Langfuse).
"""

import argparse
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.exc import SQLAlchemyError

from agents.research.evals.datasets import SPLIT_NAMES, STRESS_TEST_DATASET_NAME, dataset_name
from agents.research.evals.experiment import (
    DatasetUnavailableError,
    ExperimentClient,
    ExperimentDeps,
    ItemOutcome,
    experiment_deps,
    run_experiment,
)
from core.api.app import build_pipeline_runner
from core.config import (
    ConfigError,
    load_settings_from_env,
    require_langfuse_keys,
)
from core.db.connection import make_engine, session_factory
from core.prompt_store import PromptFetcher
from core.prompt_sync import (
    SIMONE_AGENT_NAME,
    UPLOAD_OR_USE_LOCAL_PROMPTS,
    list_agent_prompts_differing_from_production,
    read_agent_prompt_files,
)
from scripts.local_prompt_run_record import (
    build_local_prompt_run_metadata,
    local_prompts_notice,
)
from scripts.push_prompts import PROMPTS_FOLDER, describe_current_git_commit

STRESS_TEST_CHOICE = "stress-test"
# Each command-line choice and the full name of the Langfuse dataset it runs on.
DATASET_NAME_BY_CHOICE: dict[str, str] = {
    **{split: dataset_name(1, split) for split in SPLIT_NAMES},
    STRESS_TEST_CHOICE: STRESS_TEST_DATASET_NAME,
}


class StartupError(Exception):
    """Something the run needs is unreachable; the message is safe to print."""


@dataclass(frozen=True)
class Setup:
    deps: ExperimentDeps
    langfuse: ExperimentClient  # the pipeline's own client, so traces nest under the items
    prompts: PromptFetcher  # for checking the prompt files against Langfuse production
    max_concurrency: int
    flush: Callable[[], None]
    use_local_prompts: bool = False  # run on the prompt files; no comparison with Langfuse


def real_setup() -> Setup:
    """Settings, a database check, and the same pipeline the API runs."""
    settings = load_settings_from_env()
    require_langfuse_keys(settings)  # the dataset and the prompt check are both in Langfuse
    factory = session_factory(make_engine(settings.database_url))
    try:
        with factory() as session:
            session.execute(sa.text("SELECT 1"))
    except SQLAlchemyError as error:
        raise StartupError(f"database unreachable ({type(error).__name__})") from None
    built = build_pipeline_runner(settings, factory)
    return Setup(
        deps=experiment_deps(factory, built.run),
        langfuse=built.langfuse,
        prompts=built.langfuse,
        max_concurrency=settings.max_concurrent_runs,
        flush=built.flush,
        use_local_prompts=settings.use_local_prompts,
    )


def default_name(now: datetime) -> str:
    return now.strftime("%Y-%m-%d %H:%M")


def _stale_prompts(folder: Path, client: PromptFetcher) -> list[str]:
    """Names of Simone's prompt files whose text differs from (or is missing in) production.

    Only Simone's prompts are checked: another agent's unpushed prompt must not block this run.
    Raises ``StartupError`` when the check itself cannot be done.
    """
    try:
        return list_agent_prompts_differing_from_production(folder, SIMONE_AGENT_NAME, client)
    except Exception as error:
        raise StartupError(
            f"could not compare prompts with Langfuse ({type(error).__name__})"
        ) from None


def _print_item(outcome: ItemOutcome) -> None:
    print(f"{outcome.status:<12}  {outcome.brief_id or '-':<26}  {outcome.topic}", flush=True)


def _counts(items: Sequence[ItemOutcome]) -> str:
    counts = Counter(item.status for item in items)
    parts = ", ".join(f"{count} {status}" for status, count in sorted(counts.items()))
    return f"{len(items)} topics: {parts}"


def main(
    argv: Sequence[str] | None = None,
    *,
    setup: Callable[[], Setup] = real_setup,
    now: Callable[[], datetime] = datetime.now,
    describe_git_commit: Callable[[], str] = describe_current_git_commit,
) -> int:
    parser = argparse.ArgumentParser(description="Run Simone on a test-topic set in Langfuse.")
    parser.add_argument("dataset", choices=list(DATASET_NAME_BY_CHOICE))
    parser.add_argument("--name", help="label for the run (default: the date and time)")
    try:
        args = parser.parse_args(argv)
    except SystemExit as stop:
        return 0 if stop.code == 0 else 1  # --help is fine; any other argument problem is 1
    chosen_dataset_name = DATASET_NAME_BY_CHOICE[args.dataset]
    label: str | None = args.name
    if label is not None and not label.strip():
        print("--name must not be blank")
        return 1
    name = label.strip() if label is not None else default_name(now())

    try:
        ready = setup()
    except (ConfigError, StartupError) as error:
        print(f"Couldn't start: {error}")
        return 2
    try:
        local_prompt_run_metadata: dict[str, str] | None = None
        if ready.use_local_prompts:
            git_commit = describe_git_commit()
            local_prompt_run_metadata = build_local_prompt_run_metadata(
                read_agent_prompt_files(PROMPTS_FOLDER, SIMONE_AGENT_NAME), git_commit
            )
            print(local_prompts_notice(git_commit))
        elif stale := _stale_prompts(PROMPTS_FOLDER, ready.prompts):
            print(f"Couldn't start: prompts differ from Langfuse production: {', '.join(stale)}")
            print(UPLOAD_OR_USE_LOCAL_PROMPTS)
            return 2
        run = run_experiment(
            chosen_dataset_name,
            name=name,
            deps=ready.deps,
            langfuse=ready.langfuse,
            max_concurrency=ready.max_concurrency,
            on_item=_print_item,
            extra_run_metadata=local_prompt_run_metadata,
        )
    except (StartupError, DatasetUnavailableError) as error:
        print(f"Couldn't start: {error}")
        return 2
    finally:
        ready.flush()  # after the run, so its traces are sent

    print(f"Langfuse experiment: {run.url or f'link unavailable (run {run.run_name!r})'}")
    print(_counts(run.items))
    return 0


if __name__ == "__main__":
    sys.exit(main())
