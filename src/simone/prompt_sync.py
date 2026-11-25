"""Keep the repository's prompt files and Langfuse prompt management in step.

The prompt files live in ``prompts/`` at the repository root (outside the package, so the
running app cannot read them). ``prompts/<x>.md`` is the Langfuse text prompt ``simone/<x>``.
At run time Simone reads prompts only from Langfuse (``simone.pipeline.prompt_store``); this
module is for the people editing them: ``compare`` checks each file against the ``production``
version, and ``push`` uploads the changed ones as new ``production`` versions.

Texts are compared exactly, byte for byte. Reads skip the SDK cache (``cache_ttl_seconds=0``).
A prompt Langfuse does not have counts as changed; every other client error propagates.
"""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from langfuse.api import NotFoundError
from langfuse.model import ChatPromptClient, TextPromptClient

from simone.pipeline.prompt_store import LABEL, PromptFetcher

NAME_PREFIX = "simone/"


class PromptSyncError(Exception):
    """The prompt files or Langfuse are not in a state this module can work with."""


@dataclass(frozen=True)
class PromptStatus:
    name: str
    local_version_text_matches: bool
    live_version: int | None  # None: Langfuse has no production version of this prompt


@dataclass(frozen=True)
class PushResult:
    name: str
    outcome: Literal["pushed", "unchanged"]
    version: int  # the production version after the push


class PromptSyncClient(PromptFetcher, Protocol):
    """The part of the Langfuse client this module uses (``Langfuse`` satisfies it)."""

    def create_prompt(
        self,
        *,
        name: str,
        prompt: str,
        labels: list[str],
        type: Literal["text"],
        commit_message: str | None,
    ) -> TextPromptClient | ChatPromptClient: ...


def local_prompts(folder: Path) -> dict[str, str]:
    """Langfuse name -> exact file text, for every ``*.md`` file in ``folder``."""
    found = {
        NAME_PREFIX + path.stem: path.read_bytes().decode("utf-8")
        for path in sorted(folder.glob("*.md"))
    }
    if not found:
        raise PromptSyncError(f"no prompt files in {folder}")
    return found


def _production(client: PromptFetcher, name: str) -> TextPromptClient | None:
    try:
        found = client.get_prompt(name, label=LABEL, type="text", cache_ttl_seconds=0)
    except NotFoundError:
        return None
    if not isinstance(found, TextPromptClient):
        raise PromptSyncError(f"{name} in Langfuse is not a text prompt")
    return found


def _status(name: str, text: str, live: TextPromptClient | None) -> PromptStatus:
    return PromptStatus(
        name=name,
        local_version_text_matches=live is not None and live.prompt == text,
        live_version=live.version if live is not None else None,
    )


def compare(local: dict[str, str], client: PromptFetcher) -> list[PromptStatus]:
    """Each local prompt against its Langfuse ``production`` version, in name order."""
    return [_status(name, local[name], _production(client, name)) for name in sorted(local)]


def push(
    local: dict[str, str],
    client: PromptSyncClient,
    *,
    commit_message: str,
    on_result: Callable[[PushResult], None] | None = None,
) -> list[PushResult]:
    """Upload each changed prompt as a new ``production`` version, then check it landed.

    Raises ``PromptSyncError`` when ``production`` does not hold the local text afterwards.
    """
    results: list[PushResult] = []
    for name in sorted(local):
        text = local[name]
        live = _production(client, name)
        if live is not None and live.prompt == text:
            result = PushResult(name, outcome="unchanged", version=live.version)
        else:
            client.create_prompt(
                name=name,
                prompt=text,
                labels=[LABEL],
                type="text",
                commit_message=commit_message,
            )
            landed = _production(client, name)
            if landed is None or landed.prompt != text:
                raise PromptSyncError(
                    f"{name}: after the push, production does not hold the local text"
                )
            result = PushResult(name, outcome="pushed", version=landed.version)
        results.append(result)
        if on_result is not None:
            on_result(result)
    return results
