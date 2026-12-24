"""Prompts kept in Langfuse prompt management. There is no local fallback: a prompt that
cannot be fetched stops the run.

The text is edited in the repository's ``prompts/`` folder and pushed to Langfuse with
``scripts.push_prompts`` (see ``core.prompt_sync``); the running app never reads those files.

Caching is off (``cache_ttl_seconds=0``): the SDK's cache would serve a stale copy when a refresh
fails, which would let runs carry on through an outage. Fetching fresh on every run also means an
edit in Langfuse takes effect on the next run. A fetch that fails for a passing reason (a dropped
connection, a busy server) is tried twice more, a few seconds apart: a video asks for some prompts
only after ten minutes of paid work, and one blip there failed it (2026-12-22).
"""

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, Protocol

from langfuse.api.core.api_error import ApiError
from langfuse.model import ChatPromptClient, TextPromptClient

# The research prompts before angle first. They stay in Langfuse, untouched, for old code; the
# run no longer fetches them.
PLAN_PROMPT = "simone/plan"
EXTRACT_PROMPT = "simone/extract"
# Angle first (ADR 0040). A changed prompt gets a new name, so old code never runs a new prompt
# and new code never runs an old one.
PLAN_ANGLE_PROMPT = "simone/plan_angle"
CHOOSE_ANGLE_PROMPT = "simone/choose_angle"
TARGET_QUERIES_PROMPT = "simone/target_queries"
EXTRACT_FOR_QUESTION_PROMPT = "simone/extract_for_question"
# Main answer first (feature 1). These are new, so they get new names and old code never runs them.
CHOOSE_MAIN_ANSWER_PROMPT = "simone/choose_main_answer"
ENRICHING_QUERIES_PROMPT = "simone/enriching_queries"
EXTRACT_FOR_MAIN_ANSWER_PROMPT = "simone/extract_for_main_answer"
CROSS_CHECK_PROMPT = "simone/cross_check"
REFLECT_PROMPT = "simone/reflect"
# Revising a brief whose answer is locked. ``simone/revise`` tells the model it writes the answer:
# it stays in Langfuse, untouched, for old code, and the run no longer fetches it.
REVISE_FOR_MAIN_ANSWER_PROMPT = "simone/revise_for_main_answer"
REVISE_PROMPT = "simone/revise"
LABEL = "production"
# The waits before the second and third tries of a fetch that failed for a passing reason.
WAITS_BEFORE_TRYING_AGAIN_SECONDS = (2.0, 6.0)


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
    def get(self, name: str) -> FetchedPrompt:
        """The ``production`` version of a prompt."""
        ...

    def get_version(self, name: str, version: int) -> FetchedPrompt:
        """Exactly this version of a prompt, whatever its labels (the judge's lock, ADR 0012)."""
        ...


class PromptFetcher(Protocol):
    """The part of the Langfuse client this module uses (``Langfuse`` satisfies it)."""

    def get_prompt(
        self,
        name: str,
        *,
        version: int | None = None,
        label: str | None = None,
        type: Literal["text"] = "text",
        cache_ttl_seconds: int | None = None,
    ) -> TextPromptClient | ChatPromptClient: ...


def _is_worth_trying_again(error: Exception) -> bool:
    """A passing failure: anything but Langfuse answering that the request itself is wrong (a
    missing prompt or version, a bad key). Too many requests is passing too."""
    if isinstance(error, ApiError) and error.status_code is not None:
        return error.status_code >= 500 or error.status_code in (408, 429)
    return True


def _reason(error: Exception) -> str:
    name = type(error).__name__
    if isinstance(error, ApiError) and error.status_code is not None:
        return f"{name} {error.status_code}"
    return name


class LangfusePromptSource:
    """Fetches a text prompt: the ``production`` version, or an exact version. Building it makes
    no network call."""

    def __init__(
        self, langfuse: PromptFetcher, *, sleep: Callable[[float], None] = time.sleep
    ) -> None:
        self._langfuse = langfuse
        self._sleep = sleep

    def get(self, name: str) -> FetchedPrompt:
        # The SDK picks the client class from the server's answer, not from ``type``.
        found = self._fetch_trying_again(
            name,
            lambda: self._langfuse.get_prompt(name, label=LABEL, type="text", cache_ttl_seconds=0),
        )
        return _text_prompt(name, found)

    def get_version(self, name: str, version: int) -> FetchedPrompt:
        # By version only: a label would pick whatever version it points to now.
        found = self._fetch_trying_again(
            name,
            lambda: self._langfuse.get_prompt(
                name, version=version, type="text", cache_ttl_seconds=0
            ),
        )
        fetched = _text_prompt(name, found)
        if fetched.version != version:
            raise PromptUnavailableError(name, f"got version {fetched.version}, not {version}")
        return fetched

    def _fetch_trying_again(
        self, name: str, fetch: Callable[[], TextPromptClient | ChatPromptClient]
    ) -> TextPromptClient | ChatPromptClient:
        """``fetch``, tried again after each wait while it fails for a passing reason."""
        for wait in WAITS_BEFORE_TRYING_AGAIN_SECONDS:
            try:
                return fetch()
            except Exception as error:
                if not _is_worth_trying_again(error):
                    raise PromptUnavailableError(name, _reason(error)) from error
            self._sleep(wait)
        try:
            return fetch()
        except Exception as error:
            raise PromptUnavailableError(name, _reason(error)) from error


def _text_prompt(name: str, found: TextPromptClient | ChatPromptClient) -> FetchedPrompt:
    if not isinstance(found, TextPromptClient):
        raise PromptUnavailableError(name, "not a text prompt")
    return FetchedPrompt(name=found.name, version=found.version, text=found.prompt)
