"""At server startup: warn when an agent's prompt file differs from Langfuse ``production``
(ADR 0039, amended 2026-12-03). It covers the scriptwriter's prompt and the publisher's.

Board scripts and post drafts are written with the ``production`` prompt, fetched at each job, so
a local edit that hasn't been pushed doesn't reach them. The server only warns: refusing to start
would take research down too. The prompt files live in the repository, so the check needs a
checkout.
"""

import logging
from pathlib import Path

from core.prompt_store import PromptFetcher
from core.prompt_sync import (
    PUSH_PROMPTS_COMMAND,
    list_agent_prompts_differing_from_production,
)

logger = logging.getLogger(__name__)

# The repository's ``prompts/`` folder: this file is ``src/core/<this>.py``.
REPOSITORY_PROMPTS_FOLDER = Path(__file__).resolve().parents[2] / "prompts"


def warn_if_agent_prompt_differs(
    prompt_fetcher: PromptFetcher,
    agent_name: str,
    prompts_folder: Path = REPOSITORY_PROMPTS_FOLDER,
) -> None:
    """Log a warning naming each of the agent's prompts whose file differs from production.
    Never raises: a failed comparison is logged by its error type only (its message could hold a
    key)."""
    try:
        differing_prompt_names = list_agent_prompts_differing_from_production(
            prompts_folder, agent_name, prompt_fetcher
        )
    except Exception as error:
        logger.warning(
            "couldn't compare the %s prompt files with Langfuse (%s)",
            agent_name,
            type(error).__name__,
        )
        return
    if differing_prompt_names:
        logger.warning(
            "%s prompt files differ from Langfuse production: %s. Board work uses production; "
            "run `%s` to push the files.",
            agent_name,
            ", ".join(differing_prompt_names),
            PUSH_PROMPTS_COMMAND,
        )
