"""The one error the LLM wrapper raises."""

from typing import Literal

StepName = Literal["plan", "extract", "cross_check", "synthesize", "reflect", "judge_true"]

ErrorKind = Literal[
    "http",
    "timeout",
    "credits",
    "auth",
    "bad_request",
    "provider_error",
    "truncated",
    "refusal",
    "empty",
    "schema",
]


class LLMCallError(Exception):
    """A failed OpenRouter call after the wrapper's retries. Never contains the API key."""

    def __init__(
        self, step: StepName, kind: ErrorKind, detail: str, status: int | None = None
    ) -> None:
        self.step = step
        self.kind = kind
        self.status = status
        self.detail = detail
        super().__init__(self.error_detail())

    def error_detail(self) -> str:
        """The ``briefs.error_detail`` string: ``openrouter:<step>: <kind> (<status>)``."""
        status = "no status" if self.status is None else str(self.status)
        return f"openrouter:{self.step}: {self.kind} ({status})"
