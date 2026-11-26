"""Prompts kept in Langfuse prompt management. There is no local fallback: a prompt that
cannot be fetched stops the run.

The text is edited in the repository's ``prompts/`` folder and pushed to Langfuse with
``scripts.push_prompts`` (see ``simone.prompt_sync``); the running app never reads those files.

Caching is off (``cache_ttl_seconds=0``): the SDK's cache would serve a stale copy when a refresh
fails, which would let runs carry on through an outage. Fetching fresh on every run also means an
edit in Langfuse takes effect on the next run.
"""

from dataclasses import dataclass
from typing import Literal, Protocol

from langfuse.api.core.api_error import ApiError
from langfuse.model import ChatPromptClient, TextPromptClient

PLAN_PROMPT = "simone/plan"
EXTRACT_PROMPT = "simone/extract"
CROSS_CHECK_PROMPT = "simone/cross_check"
REFLECT_PROMPT = "simone/reflect"
REVISE_PROMPT = "simone/revise"
LABEL = "production"


@dataclass(frozen=True)
class FetchedPrompt:
    name: str
    version: int
    text: str


class PromptUnavailableError(Exception):
    """A prompt could not be fetched from Langfuse. Never carries response bodies or keys."""

    def __init__(self, name: str, reason: str) -> None:
        self.name = name
        self.reason = reason
        super().__init__(self.error_detail())

    def error_detail(self) -> str:
        """The ``briefs.error_detail`` string."""
        return f"prompts: could not fetch {self.name} from Langfuse ({self.reason})"


class PromptSource(Protocol):
    def get(self, name: str) -> FetchedPrompt: ...


class PromptFetcher(Protocol):
    """The part of the Langfuse client this module uses (``Langfuse`` satisfies it)."""

    def get_prompt(
        self,
        name: str,
        *,
        label: str | None = None,
        type: Literal["text"] = "text",
        cache_ttl_seconds: int | None = None,
    ) -> TextPromptClient | ChatPromptClient: ...


def _reason(error: Exception) -> str:
    name = type(error).__name__
    if isinstance(error, ApiError) and error.status_code is not None:
        return f"{name} {error.status_code}"
    return name


class LangfusePromptSource:
    """Fetches the ``production`` version of a text prompt. Building it makes no network call."""

    def __init__(self, langfuse: PromptFetcher) -> None:
        self._langfuse = langfuse

    def get(self, name: str) -> FetchedPrompt:
        try:
            # The SDK picks the client class from the server's answer, not from ``type``.
            found = self._langfuse.get_prompt(name, label=LABEL, type="text", cache_ttl_seconds=0)
        except Exception as error:
            raise PromptUnavailableError(name, _reason(error)) from error
        if not isinstance(found, TextPromptClient):
            raise PromptUnavailableError(name, "not a text prompt")
        return FetchedPrompt(name=found.name, version=found.version, text=found.prompt)
