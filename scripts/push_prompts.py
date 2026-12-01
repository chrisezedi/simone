"""Push every agent's prompt files in ``prompts/`` to Langfuse as new ``production`` versions.

    uv run python -m scripts.push_prompts

Only prompts whose text differs from Langfuse ``production`` are pushed; each push is read back
to check it landed. Simone's files directly in ``prompts/`` and each agent's subfolder (e.g.
``prompts/scriptwriter/``) are all pushed. Prints one line per prompt (``pushed vN`` or
``unchanged vN``). The commit message is the short git commit, noting uncommitted changes. Run it
before every experiment: an agent's run command refuses to start while one of its own prompt
files differs from Langfuse.
Exit codes: 0 done, 1 bad arguments, 2 failed (settings missing, Langfuse failed, or a push did
not land).
Needs only the Langfuse keys and base URL.
"""

import argparse
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from langfuse.api.core.api_error import ApiError

from scripts.load_topics import langfuse_from_env
from simone.config import ConfigError
from simone.prompt_sync import (
    PromptSyncClient,
    PromptSyncError,
    PushResult,
    push,
    read_prompt_files_of_every_agent,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
PROMPTS_FOLDER = REPO_ROOT / "prompts"

# git arguments -> stdout; raises when git is missing or fails.
GitRunner = Callable[[list[str]], str]


def _run_git(args: list[str]) -> str:
    done = subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=True)
    return done.stdout


def git_commit_message(git: GitRunner = _run_git) -> str:
    """``<short HEAD>``, plus `` (uncommitted changes)`` when the tree is dirty."""
    try:
        head = git(["rev-parse", "--short", "HEAD"]).strip()
        dirty = bool(git(["status", "--porcelain"]).strip())
    except (OSError, subprocess.CalledProcessError):
        return "manual push"
    return f"{head} (uncommitted changes)" if dirty else head


def langfuse_client() -> PromptSyncClient:
    return langfuse_from_env()


def describe_push_failure(error: Exception) -> str:
    """Why a push failed, safe to print: our own messages in full, otherwise only the error's
    type (and HTTP status), because its message could hold a key or a response body."""
    if isinstance(error, (ConfigError, PromptSyncError)):
        return str(error)
    if isinstance(error, ApiError) and error.status_code is not None:
        return f"{type(error).__name__} {error.status_code}"
    return type(error).__name__


def _print_result(result: PushResult) -> None:
    print(f"{result.name}: {result.outcome} v{result.version}", flush=True)


def main(
    argv: Sequence[str] | None = None,
    *,
    folder: Path = PROMPTS_FOLDER,
    client_factory: Callable[[], PromptSyncClient] = langfuse_client,
    message: Callable[[], str] = git_commit_message,
) -> int:
    parser = argparse.ArgumentParser(description="Push changed prompt files to Langfuse.")
    try:
        parser.parse_args(argv)
    except SystemExit as stop:
        return 0 if stop.code == 0 else 1  # --help is fine; any argument is a mistake
    try:
        every_agent_prompt_texts_by_name = read_prompt_files_of_every_agent(folder)
        push(
            every_agent_prompt_texts_by_name,
            client_factory(),
            commit_message=message(),
            on_result=_print_result,
        )
    except Exception as error:  # any settings, Langfuse or network failure: stop, don't retry
        print(
            f"Push failed: {describe_push_failure(error)} — fix it and re-run "
            "(pushed lines above stand)"
        )
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
