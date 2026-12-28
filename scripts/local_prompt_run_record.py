"""What an experiment or judge test run on local prompt files writes into its Langfuse metadata.

Langfuse has no version number for a local file, so the run records the git commit and a
fingerprint of the prompt text: two runs with different wording can then be told apart, even
when the edit wasn't committed.
"""

import hashlib
import json
from collections.abc import Mapping

PROMPT_FINGERPRINT_LENGTH = 12


def build_local_prompt_run_metadata(
    prompt_texts_by_name: Mapping[str, str], git_commit: str
) -> dict[str, str]:
    """The run metadata for a run on these local prompt files. Langfuse wants string values."""
    names_and_texts = json.dumps(sorted(prompt_texts_by_name.items()))
    fingerprint = hashlib.sha256(names_and_texts.encode("utf-8")).hexdigest()
    return {
        "prompt_source": "local files",
        "git_commit": git_commit,
        "prompt_fingerprint": fingerprint[:PROMPT_FINGERPRINT_LENGTH],
    }


def local_prompts_notice(git_commit: str) -> str:
    """The line a command prints so the owner knows which prompts are being run."""
    return f"Running on the local prompt files (commit {git_commit})."
