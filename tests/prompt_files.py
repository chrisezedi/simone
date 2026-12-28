"""The prompt files in the repository's ``prompts/`` folder, for tests that guard their wording.

The files are what gets pushed to Langfuse, and what Simone reads with local prompts on.
"""

from pathlib import Path

PROMPTS_FOLDER = Path(__file__).resolve().parent.parent / "prompts"


def repo_prompt(name: str) -> str:
    """The exact text of ``prompts/<name>.md``."""
    return (PROMPTS_FOLDER / f"{name}.md").read_bytes().decode("utf-8")
