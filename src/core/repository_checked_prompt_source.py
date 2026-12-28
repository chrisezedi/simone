"""What the running app reads with Langfuse on: the ``production`` prompt, but only while its text
is the repository's, so code and prompts always change together."""

from langfuse.api import NotFoundError

from core.prompt_store import (
    FetchedPrompt,
    PromptDiffersFromRepositoryError,
    PromptSource,
    PromptUnavailableError,
)


class RepositoryCheckedPromptSource:
    """A ``PromptSource`` that refuses a Langfuse prompt differing from the repository's file."""

    def __init__(self, langfuse_prompts: PromptSource, repository_prompts: PromptSource) -> None:
        self._langfuse_prompts = langfuse_prompts
        self._repository_prompts = repository_prompts

    def get(self, name: str) -> FetchedPrompt:
        repository_prompt = self._repository_prompts.get(name)
        try:
            fetched = self._langfuse_prompts.get(name)
        except PromptUnavailableError as error:
            # Langfuse answering "no such prompt" means it was never uploaded.
            if isinstance(error.__cause__, NotFoundError):
                raise PromptDiffersFromRepositoryError(name) from error
            raise
        if fetched.text != repository_prompt.text:
            raise PromptDiffersFromRepositoryError(name)
        return fetched
