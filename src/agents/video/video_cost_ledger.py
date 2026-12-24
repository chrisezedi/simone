"""What a video has cost, call by call, and the check that keeps it under the cost limit.

Every paid call adds one entry to ``cost-ledger.json`` in the video's working folder, written in
one piece straight after the call, so a run that stops later still counts what it spent.

Who pays (ADR 0048):
- a Claude call made with the owner's own Anthropic key (``is_byok``) puts the upstream cost on
  the Anthropic credit and OpenRouter's small fee (``usage.cost``) on the OpenRouter balance;
- a Claude call OpenRouter served from its own credits (the key failed or ran out) is all
  OpenRouter, and adds a note so the owner sees it;
- voice, transcription and pictures are always OpenRouter;
- photo searches are paid to Exa.

The ledger is kept across runs of the same video: each run starts with ``start_run`` and its
entries carry its number, so the owner sees this run's spending and the total.

Before each paid call, the job asks the ledger whether the call's worst case still fits under
the limit; if not, the video stops with "Cost limit reached".
"""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, TypeAdapter

from agents.video.video_steps import VideoStep
from agents.video.video_working_folder import save_text_in_one_piece
from core.config import ModelPrice
from core.llm.client import Usage

__all__ = [
    "IMAGE_AS_CHARACTERS",
    "NOT_PAID_FROM_ANTHROPIC_NOTE",
    "CostLedger",
    "CostLedgerEntry",
    "CostLimitReachedError",
    "ModelPrice",
    "worst_case_call_cost_usd",
]

# A picture sent to Opus counts as about this many characters when guessing a call's worst case.
IMAGE_AS_CHARACTERS = 12_000

NOT_PAID_FROM_ANTHROPIC_NOTE = "Some Claude calls were paid from your OpenRouter balance"

# A token is never shorter than about 3 characters of English or code, so this over-counts the
# prompt a little: the worst case stays a worst case.
CHARACTERS_PER_TOKEN_AT_LEAST = 3


class CostLedgerEntry(BaseModel):
    """One paid call. ``is_byok`` is ``None`` for services that aren't Claude."""

    step: VideoStep
    service: Literal["claude", "openrouter", "exa"]
    model: str | None
    anthropic_usd: float
    openrouter_usd: float
    exa_usd: float = 0.0  # (ledgers saved before Exa photo searches: 0)
    generation_id: str | None
    is_byok: bool | None
    run: int = 1  # which run of this video made the call (ledgers saved before runs: 1)


_ENTRIES = TypeAdapter(list[CostLedgerEntry])


def worst_case_call_cost_usd(
    *, prompt_characters: int, max_tokens: int, price: ModelPrice
) -> float:
    """The most one call can cost: the whole prompt, plus every output token it is allowed
    (reasoning counts against ``max_tokens`` too)."""
    prompt_tokens = prompt_characters / CHARACTERS_PER_TOKEN_AT_LEAST
    return (
        prompt_tokens * price.input_usd_per_million + max_tokens * price.output_usd_per_million
    ) / 1_000_000


class CostLimitReachedError(Exception):
    """The next call could take the video past its cost limit, so it isn't made."""

    def __init__(self, spent_usd: float) -> None:
        super().__init__(f"Cost limit reached (${spent_usd:.2f} spent)")
        self.spent_usd = spent_usd


class CostLedger:
    """The video's paid calls, kept in one JSON file."""

    def __init__(
        self, path: Path, on_cost_added: Callable[["CostLedger"], None] | None = None
    ) -> None:
        """``on_cost_added`` is told after each paid call is saved (the board writes the cost
        to the video's row)."""
        self._path = path
        self._run = 1
        self._on_cost_added = on_cost_added

    def start_run(self) -> int:
        """Begin a new run of the video: the next number after the runs already recorded."""
        self._run = max((entry.run for entry in self.entries()), default=0) + 1
        return self._run

    def spent_before_this_run_usd(self) -> float:
        return sum(
            entry.anthropic_usd + entry.openrouter_usd + entry.exa_usd
            for entry in self.entries()
            if entry.run < self._run
        )

    def _counted(self, this_run_only: bool) -> list[CostLedgerEntry]:
        entries = self.entries()
        return [entry for entry in entries if entry.run == self._run] if this_run_only else entries

    def entries(self) -> list[CostLedgerEntry]:
        if not self._path.exists():
            return []
        return _ENTRIES.validate_json(self._path.read_bytes())

    def add_claude_call(self, step: VideoStep, usage: Usage, generation_id: str | None) -> None:
        """Record one Claude call, split by who pays for it."""
        paid_by_owners_key = usage.is_byok is True
        reported = usage.reported_cost or 0.0
        self._add(
            CostLedgerEntry(
                step=step,
                service="claude",
                model=usage.model,
                anthropic_usd=(usage.upstream_cost or 0.0) if paid_by_owners_key else 0.0,
                openrouter_usd=reported,
                generation_id=generation_id,
                is_byok=usage.is_byok,
            )
        )

    def add_claude_spend(
        self, step: VideoStep, model: str | None, *, total_usd: float, is_byok: bool | None
    ) -> None:
        """Record Claude spending known only as a total (the structured client's retries):
        the owner's Anthropic credit when it was BYOK, otherwise OpenRouter."""
        paid_by_owners_key = is_byok is True
        self._add(
            CostLedgerEntry(
                step=step,
                service="claude",
                model=model,
                anthropic_usd=total_usd if paid_by_owners_key else 0.0,
                openrouter_usd=0.0 if paid_by_owners_key else total_usd,
                generation_id=None,
                is_byok=is_byok,
            )
        )

    def add_openrouter_spend(self, step: VideoStep, amount_usd: float | None) -> None:
        """Record spending on OpenRouter's own services (voice, transcription, pictures)."""
        if amount_usd is None:
            return
        self._add(
            CostLedgerEntry(
                step=step,
                service="openrouter",
                model=None,
                anthropic_usd=0.0,
                openrouter_usd=amount_usd,
                generation_id=None,
                is_byok=None,
            )
        )

    def add_exa_spend(self, step: VideoStep, amount_usd: float) -> None:
        """Record spending on Exa's photo searches."""
        self._add(
            CostLedgerEntry(
                step=step,
                service="exa",
                model=None,
                anthropic_usd=0.0,
                openrouter_usd=0.0,
                exa_usd=amount_usd,
                generation_id=None,
                is_byok=None,
            )
        )

    def anthropic_usd(self, *, this_run_only: bool = False) -> float:
        return sum(entry.anthropic_usd for entry in self._counted(this_run_only))

    def openrouter_usd(self, *, this_run_only: bool = False) -> float:
        return sum(entry.openrouter_usd for entry in self._counted(this_run_only))

    def openrouter_and_exa_usd(self, *, this_run_only: bool = False) -> float:
        """Everything not paid from the Anthropic credit: the board stores these two together."""
        return self.openrouter_usd(this_run_only=this_run_only) + sum(
            entry.exa_usd for entry in self._counted(this_run_only)
        )

    def total_usd(self, *, this_run_only: bool = False) -> float:
        return self.anthropic_usd(this_run_only=this_run_only) + self.openrouter_and_exa_usd(
            this_run_only=this_run_only
        )

    def notes(self) -> list[str]:
        """Plain-words notes for the owner about how the video was paid for."""
        claude_calls = [entry for entry in self.entries() if entry.service == "claude"]
        if any(entry.is_byok is not True for entry in claude_calls):
            return [NOT_PAID_FROM_ANTHROPIC_NOTE]
        return []

    def make_sure_there_is_room_for(self, *, worst_case_usd: float, limit_usd: float) -> None:
        """Raise ``CostLimitReachedError`` if a call costing ``worst_case_usd`` could take the
        video past ``limit_usd``."""
        spent = self.total_usd()
        if spent + worst_case_usd > limit_usd:
            raise CostLimitReachedError(spent)

    def _add(self, entry: CostLedgerEntry) -> None:
        entries = [*self.entries(), entry.model_copy(update={"run": self._run})]
        text = json.dumps([saved.model_dump(mode="json") for saved in entries], indent=2)
        save_text_in_one_piece(self._path, text)
        if self._on_cost_added is not None:
            self._on_cost_added(self)
