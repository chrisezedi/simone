"""Keep the repository's prompt files and Langfuse prompt management in step.

The prompt files live in ``prompts/`` at the repository root, outside the package. Each agent has
its own prompts and its own Langfuse prefix:

- files directly in ``prompts/`` are Simone's: ``prompts/<x>.md`` is ``simone/<x>``;
- files in an agent's subfolder are that agent's: ``prompts/scriptwriter/<x>.md`` is
  ``scriptwriter/<x>``.

At run time the agents read prompts from Langfuse (``core.prompt_store``), where each must equal
its file, or from these files when ``SIMONE_USE_LOCAL_PROMPTS`` is on
(``core.local_prompt_source``). The rest of this module is for the people editing them. Before a
run starts, the agent's run command checks only its own prompts
(``list_agent_prompts_differing_from_production``), so an unpushed edit to one agent's prompt
never blocks another agent. ``push`` uploads the changed ones as new ``production`` versions, and
the push command gathers every agent's prompts.

Texts are compared exactly, byte for byte. Reads skip the SDK cache (``cache_ttl_seconds=0``).
A prompt Langfuse does not have counts as changed; every other client error propagates.
"""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from langfuse.api import NotFoundError
from langfuse.model import ChatPromptClient, TextPromptClient

from core.prompt_store import LABEL, PUSH_PROMPTS_COMMAND, PromptFetcher

# The repository's ``prompts/`` folder: this file is ``src/core/<this>.py``.
REPOSITORY_PROMPTS_FOLDER = Path(__file__).resolve().parents[2] / "prompts"

# Simone's prompt files sit directly in ``prompts/`` because they were there before any other
# agent existed; moving them into ``prompts/simone/`` was rejected (ADR 0020).
SIMONE_AGENT_NAME = "simone"
# The scriptwriter's prompt files are in ``prompts/scriptwriter/``, named ``scriptwriter/<x>``.
SCRIPTWRITER_AGENT_NAME = "scriptwriter"
# The publisher's prompt files are in ``prompts/publisher/``, named ``publisher/<x>``.
PUBLISHER_AGENT_NAME = "publisher"

# What to do when a run command finds a prompt file that Langfuse doesn't hold. Uploading works
# only on ``main``, so a branch tries its files with local prompts.
UPLOAD_OR_USE_LOCAL_PROMPTS = (
    f"Upload them from main with `{PUSH_PROMPTS_COMMAND}`, or set "
    "SIMONE_USE_LOCAL_PROMPTS=true to try the files on this branch."
)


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


def _agent_prompt_folder(prompts_folder: Path, agent_name: str) -> Path:
    """The folder holding one agent's prompt files: ``prompts/`` for Simone, else its subfolder."""
    if agent_name == SIMONE_AGENT_NAME:
        return prompts_folder
    return prompts_folder / agent_name


def read_agent_prompt_files(prompts_folder: Path, agent_name: str) -> dict[str, str]:
    """Langfuse name -> exact file text, for every ``*.md`` prompt file of one agent.

    Raises ``PromptSyncError`` when the agent has no prompt files (its folder is missing or
    holds no ``*.md`` file).
    """
    agent_folder = _agent_prompt_folder(prompts_folder, agent_name)
    prompt_texts_by_name: dict[str, str] = {}
    # A missing folder globs to nothing, so it gets the same error as an empty one.
    for prompt_file in sorted(agent_folder.glob("*.md")):
        langfuse_name = f"{agent_name}/{prompt_file.stem}"
        # Read bytes, not text: text mode would turn \r\n into \n and hide a real difference.
        prompt_texts_by_name[langfuse_name] = prompt_file.read_bytes().decode("utf-8")
    if not prompt_texts_by_name:
        raise PromptSyncError(f"no prompt files for {agent_name} in {agent_folder}")
    return prompt_texts_by_name


def list_agent_names(prompts_folder: Path) -> list[str]:
    """Simone first, then one agent per subfolder of ``prompts/``, in name order."""
    agent_names = [SIMONE_AGENT_NAME]
    for subfolder in sorted(prompts_folder.iterdir()):
        # Hidden folders are editor or system clutter (``.obsidian``, ``.vscode``), not agents.
        if subfolder.is_dir() and not subfolder.name.startswith("."):
            agent_names.append(subfolder.name)
    return agent_names


def read_prompt_files_of_every_agent(prompts_folder: Path) -> dict[str, str]:
    """Langfuse name -> exact file text, for every agent's prompt files: what push
    uploads, and what Simone reads with local prompts on.

    Raises ``PromptSyncError`` when any agent has no prompt files.
    """
    prompt_texts_by_name: dict[str, str] = {}
    for agent_name in list_agent_names(prompts_folder):
        prompt_texts_by_name.update(read_agent_prompt_files(prompts_folder, agent_name))
    return prompt_texts_by_name


def list_agent_prompts_differing_from_production(
    prompts_folder: Path, agent_name: str, client: PromptFetcher
) -> list[str]:
    """Names of one agent's prompts whose file text differs from (or is missing in) production.

    Other agents' prompt files are not read, so they can never block this agent's run.
    """
    agent_prompt_texts_by_name = read_agent_prompt_files(prompts_folder, agent_name)
    prompt_statuses = compare(agent_prompt_texts_by_name, client)
    differing_prompt_names: list[str] = []
    for prompt_status in prompt_statuses:
        if not prompt_status.local_version_text_matches:
            differing_prompt_names.append(prompt_status.name)
    return differing_prompt_names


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
