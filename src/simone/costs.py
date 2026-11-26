"""Per-run cost tracking: each paid call adds what it cost to the current run's meter.

The meter lives in a ``ContextVar``, so concurrent runs (API worker threads, experiment items
run with ``asyncio.to_thread``) each count only their own calls. Outside a run, adding is a
no-op. Costs are tracked, never graded (owner, 2026-11-26).
"""

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Literal

CostKind = Literal["llm", "exa", "jev"]
KINDS: tuple[CostKind, ...] = ("llm", "exa", "jev")


@dataclass
class CostMeter:
    """US dollars by kind. A kind stays ``None`` until a call reports a cost for it."""

    spent: dict[CostKind, float | None] = field(default_factory=lambda: dict.fromkeys(KINDS, None))
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def add(self, kind: CostKind, amount: float | None) -> None:
        """Thread-safe: an eval run checks several facts at once on one meter."""
        if amount is None:
            return
        with self._lock:
            self.spent[kind] = (self.spent[kind] or 0.0) + amount

    def summary(self) -> dict[str, float | None]:
        """Each kind plus ``total`` (the sum of the known kinds; ``None`` when none is known)."""
        known = [v for v in self.spent.values() if v is not None]
        summary: dict[str, float | None] = {kind: self.spent[kind] for kind in KINDS}
        summary["total"] = sum(known) if known else None
        return summary


_current: ContextVar[CostMeter | None] = ContextVar("simone_cost_meter", default=None)


@contextmanager
def metered() -> Iterator[CostMeter]:
    """Count the costs of the calls made inside this block on a fresh meter."""
    meter = CostMeter()
    token = _current.set(meter)
    try:
        yield meter
    finally:
        _current.reset(token)


def add_cost(kind: CostKind, amount: float | None) -> None:
    """Add a call's cost to the current run's meter, if there is one."""
    meter = _current.get()
    if meter is not None:
        meter.add(kind, amount)
