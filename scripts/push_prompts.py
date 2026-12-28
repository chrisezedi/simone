"""Push every agent's prompt files in ``prompts/`` to Langfuse as new ``production`` versions.

    uv run python -m scripts.push_prompts

It uploads only what is merged: it refuses unless the branch is ``main``, nothing is uncommitted
and, when there is a remote called ``origin``, ``HEAD`` is a freshly fetched ``origin/main``.
An edited prompt is tried on a branch with ``SIMONE_USE_LOCAL_PROMPTS=true``.

Only prompts whose text differs from Langfuse ``production`` are pushed; each push is read back
to check it landed. Simone's files directly in ``prompts/`` and each agent's subfolder (e.g.
``prompts/scriptwriter/``) are all pushed. Prints one line per prompt (``pushed vN`` or
``unchanged vN``). The commit message is the short git commit.
Exit codes: 0 done, 1 bad arguments, 2 failed (not allowed from here, settings missing, Langfuse
failed, or a push did not land).
Needs only the Langfuse keys and base URL.
"""

import argparse
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from langfuse.api.core.api_error import ApiError

from core.config import ConfigError
from core.prompt_sync import (
    PromptSyncClient,
    PromptSyncError,
    PushResult,
    push,
    read_prompt_files_of_every_agent,
)
from scripts.load_topics import langfuse_from_env

REPO_ROOT = Path(__file__).resolve().parent.parent
PROMPTS_FOLDER = REPO_ROOT / "prompts"

# git arguments -> stdout; raises when git is missing or fails.
GitRunner = Callable[[list[str]], str]


def _run_git(args: list[str]) -> str:
    done = subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=True)
    return done.stdout


UPLOAD_ONLY_AFTER_MERGING = (
    "Prompts are uploaded from main, after your change is merged.\n"
    "To try an edited prompt on a branch, set SIMONE_USE_LOCAL_PROMPTS=true."
)


def find_why_upload_is_refused(git: GitRunner) -> str | None:
    """Why the files here may not be uploaded, or ``None`` when they are what is merged. A git
    command that fails refuses too: not knowing is not permission."""
    try:
        branch = git(["rev-parse", "--abbrev-ref", "HEAD"]).strip()
        if branch != "main":
            return f"you are on {branch}, not main."
        # Untracked files count: a new prompt file would be uploaded without being merged.
        if git(["status", "--porcelain", "--untracked-files=normal"]).strip():
            return "there are uncommitted changes."
        # No shared copy to compare with, so a clean main is what is merged.
        if "origin" not in git(["remote"]).split():
            return None
        git(["fetch", "origin", "main"])
        if git(["rev-parse", "HEAD"]).strip() != git(["rev-parse", "FETCH_HEAD"]).strip():
            return "your main isn't the same as origin/main."
    except (OSError, subprocess.CalledProcessError):
        return "git couldn't check the branch against what is merged."
    return None


def describe_current_git_commit(git: GitRunner = _run_git) -> str:
    """``<short HEAD>``, plus `` (uncommitted changes)`` when the tree is dirty."""
    try:
        head = git(["rev-parse", "--short", "HEAD"]).strip()
        dirty = bool(git(["status", "--porcelain"]).strip())
    except (OSError, subprocess.CalledProcessError):
        return "unknown commit"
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
    message: Callable[[], str] = describe_current_git_commit,
    git: GitRunner = _run_git,
) -> int:
    parser = argparse.ArgumentParser(description="Push changed prompt files to Langfuse.")
    try:
        parser.parse_args(argv)
    except SystemExit as stop:
        return 0 if stop.code == 0 else 1  # --help is fine; any argument is a mistake
    refusal = find_why_upload_is_refused(git)
    if refusal is not None:
        print(f"Nothing was uploaded: {refusal}\n{UPLOAD_ONLY_AFTER_MERGING}")
        return 2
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
            f"Upload failed: {describe_push_failure(error)}. Fix it and run this again. "
            "Prompts listed above as pushed were uploaded."
        )
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
