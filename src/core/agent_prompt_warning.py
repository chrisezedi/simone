"""At server startup: warn when an agent's prompt file differs from Langfuse ``production``
(ADR 0039, amended 2026-12-03). It covers the scriptwriter's prompt and the publisher's.

Board scripts and post drafts are written with the ``production`` prompt, fetched at each job and
refused when it differs from the file, so a job stops after a local edit that isn't uploaded.
(With local prompts on, the files are what runs, and the server skips this check.) The server
only warns: refusing to start would take research down too. The prompt files live in the
repository, so the check needs a checkout.
"""

import logging
from pathlib import Path

from core.prompt_store import PUSH_PROMPTS_COMMAND, PromptFetcher
from core.prompt_sync import (
    REPOSITORY_PROMPTS_FOLDER,
    list_agent_prompts_differing_from_production,
)

logger = logging.getLogger(__name__)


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
            "%s prompts in Langfuse don't match the files in prompts/: %s. Board work that needs "
            "them will stop. Upload them from main with `%s`, then restart Simone.",
            agent_name,
            ", ".join(differing_prompt_names),
            PUSH_PROMPTS_COMMAND,
        )
