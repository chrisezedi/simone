"""At server startup: warn when the scriptwriter's prompt file differs from Langfuse
``production`` (ADR 0039, amended 2026-12-03).

Board scripts are written with the ``production`` prompt, fetched at each script job, so a local
edit that hasn't been pushed doesn't reach them. The server only warns: refusing to start would
take research down too. The prompt files live in the repository, so the check needs a checkout.
"""

import logging
from pathlib import Path

from simone.pipeline.prompt_store import PromptFetcher
from simone.prompt_sync import (
    PUSH_PROMPTS_COMMAND,
    SCRIPTWRITER_AGENT_NAME,
    list_agent_prompts_differing_from_production,
)

logger = logging.getLogger(__name__)

# The repository's ``prompts/`` folder: this file is ``src/simone/<this>.py``.
REPOSITORY_PROMPTS_FOLDER = Path(__file__).resolve().parents[2] / "prompts"


def warn_if_scriptwriter_prompt_differs(
    prompt_fetcher: PromptFetcher, prompts_folder: Path = REPOSITORY_PROMPTS_FOLDER
) -> None:
    """Log a warning naming each scriptwriter prompt whose file differs from production. Never
    raises: a failed comparison is logged by its error type only (its message could hold a key)."""
    try:
        differing_prompt_names = list_agent_prompts_differing_from_production(
            prompts_folder, SCRIPTWRITER_AGENT_NAME, prompt_fetcher
        )
    except Exception as error:
        logger.warning(
            "couldn't compare the scriptwriter prompt files with Langfuse (%s)",
            type(error).__name__,
        )
        return
    if differing_prompt_names:
        logger.warning(
            "scriptwriter prompt files differ from Langfuse production: %s. Board scripts use "
            "production; run `%s` to push the files.",
            ", ".join(differing_prompt_names),
            PUSH_PROMPTS_COMMAND,
        )
