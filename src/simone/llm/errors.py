"""The one error the LLM wrapper raises."""

from typing import Literal

StepName = Literal[
    "plan",
    # Angle first (ADR 0040): Simone picks one question from a quick scan, then writes searches
    # aimed at it. Same tier as planning.
    "choose_angle",
    "target_queries",
    "extract",
    "cross_check",
    "synthesize",
    "reflect",
    "judge_true",
    "write_script",  # the scriptwriter's one call, pinned by SCRIPTWRITER_PINS (not PINS)
    # The scriptwriter's judges, one step each, pinned by SCRIPT_JUDGE_PINS (not PINS).
    "judge_easy_to_understand",
    "judge_hook_grabs_attention",
    "judge_ending_pays_off_hook",
    "judge_script_grounding",
    # The video agent's picking model, pinned by VIDEO_PICKING_PINS (not PINS): a photo search
    # for each frame, then which photo best shows it. name_frame_subjects lists what a frame's
    # line names, so a named person's real photo can be looked up on Wikidata and Commons.
    "name_frame_subjects",
    "write_photo_search",
    "pick_video_picture",
]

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
        """A short, safe reason: ``openrouter:<step>: <kind> (<status>)``.

        Simone stores it as ``briefs.error_detail``; the scriptwriter saves it as a failed
        brief's ``error_detail`` output in Langfuse. It never holds keys or response bodies.
        """
        status = "no status" if self.status is None else str(self.status)
        return f"openrouter:{self.step}: {self.kind} ({status})"
