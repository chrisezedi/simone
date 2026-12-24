"""The one error the LLM wrapper raises."""

from typing import Literal

StepName = Literal[
    "plan",
    # Angle first (ADR 0040): Simone picks one question from a quick scan, then writes searches
    # aimed at it. Same tier as planning.
    "choose_angle",
    "target_queries",
    # Simone picks a leading answer, writes the second research's searches guided by it, then picks
    # the main answer the brief is built around (both picks are ``choose_main_answer``).
    "choose_main_answer",
    "enriching_queries",
    "extract",
    "cross_check",
    "synthesize",
    "reflect",
    "judge_true",
    "write_script",  # the scriptwriter's one call, pinned by SCRIPTWRITER_PINS (not PINS)
    "write_post",  # the publisher's one call (title and description), pinned by PUBLISHER_PINS
    # The scriptwriter's judges, one step each, pinned by SCRIPT_JUDGE_PINS (not PINS).
    "judge_easy_to_understand",
    "judge_hook_grabs_attention",
    "judge_ending_pays_off_hook",
    "judge_script_grounding",
    # Editorial stack videos (ADR 0056): Opus plans the cards, then picks each card's photo
    # from Commons candidates (vision).
    "video_plan_cards",
    "video_pick_photo",
    # ...after scanning the titles of a long list of search results (text only).
    "video_shortlist_photos",
    # Editorial stack arrows: Opus places the tip on the card view, then checks a marked crop.
    "video_place_arrow",
    "video_check_arrow",
    # Editorial stack AI images: Opus checks an AI image before a card shows it (vision).
    "video_check_ai_image",
    # Editorial stack AI clips: Opus checks three frames of a clip before a card plays it.
    "video_check_ai_clip",
    # Drawing (and fixing) the animated diagram of a card that explains something no camera
    # could film.
    "video_draw_diagram",
    # Editorial stack real clips: Opus picks a card's Pexels video from a still of each.
    "video_pick_real_clip",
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
