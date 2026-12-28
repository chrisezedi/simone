"""Where the running app reads its prompts from: one setting, decided in one place."""

from pathlib import Path

from core.config import Settings
from core.local_prompt_source import LocalPromptSource
from core.prompt_store import LangfusePromptSource, PromptFetcher, PromptSource
from core.prompt_sync import REPOSITORY_PROMPTS_FOLDER
from core.repository_checked_prompt_source import RepositoryCheckedPromptSource


def choose_prompt_source(
    settings: Settings,
    langfuse: PromptFetcher,
    *,
    prompts_folder: Path = REPOSITORY_PROMPTS_FOLDER,
) -> PromptSource:
    """The repository's files when ``SIMONE_USE_LOCAL_PROMPTS`` is on, else Langfuse, checked
    against those files. Never one as a fallback for the other."""
    repository_prompts = LocalPromptSource(prompts_folder)
    if settings.use_local_prompts:
        return repository_prompts
    return RepositoryCheckedPromptSource(LangfusePromptSource(langfuse), repository_prompts)
