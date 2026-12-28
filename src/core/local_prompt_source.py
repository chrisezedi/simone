"""Prompts read from the repository's ``prompts/`` folder, for running Simone without Langfuse
(``SIMONE_USE_LOCAL_PROMPTS=true``)."""

from pathlib import Path

from core.prompt_store import FetchedPrompt, PromptUnavailableError
from core.prompt_sync import read_prompt_files_of_every_agent

# A file has no version number. 0 stands for "the local file": Langfuse's versions start at 1.
LOCAL_FILE_VERSION = 0


class LocalPromptSource:
    """A ``PromptSource`` that reads every agent's prompt files once, when it is built, so code
    and prompts change together when the server restarts."""

    def __init__(self, prompts_folder: Path) -> None:
        self._prompt_texts_by_name = read_prompt_files_of_every_agent(prompts_folder)

    def get(self, name: str) -> FetchedPrompt:
        text = self._prompt_texts_by_name.get(name)
        if text is None:
            raise PromptUnavailableError(name, "no such file", looked_in="the prompts folder")
        return FetchedPrompt(name=name, version=LOCAL_FILE_VERSION, text=text)
