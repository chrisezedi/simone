"""The editorial stack video's seven steps, as the board shows them ("Step 3 of 7: Planning
cards"). They reuse the video step names the database holds (spec, council change 7); the card
look has no "Writing chapters" step."""

from simone.db.videos_repo import VideoStep

__all__ = ["CARD_STEPS_IN_ORDER", "CARD_STEP_LABELS", "card_step_number"]

CARD_STEPS_IN_ORDER: tuple[VideoStep, ...] = (
    "voicing",
    "timing",
    "planning",
    "making_pictures",
    "checking",
    "rendering",
    "saving",
)

CARD_STEP_LABELS: dict[VideoStep, str] = {
    "voicing": "Voicing",
    "timing": "Timing",
    "planning": "Planning cards",
    "making_pictures": "Finding pictures",
    # Not a card step; a row still holding it (a 3D video) shows its old label.
    "writing_chapters": "Writing chapters",
    "checking": "Checking",
    "rendering": "Rendering",
    "saving": "Saving",
}


def card_step_number(step: VideoStep) -> int:
    """1 to 7, as in "Step 3 of 7: Planning cards". A step the card look doesn't have (only an
    old 3D row could hold one) counts as the step before checking."""
    if step in CARD_STEPS_IN_ORDER:
        return CARD_STEPS_IN_ORDER.index(step) + 1
    return CARD_STEPS_IN_ORDER.index("checking")
