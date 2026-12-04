"""What was chosen for each frame's picture, saved next to it as ``pictures/frame-NN.json``.

Everything the later steps need comes from here, so a retry never has to search again: the
picture's file, where the tall crop centres (the focal point), and its credit.
"""

from typing import Literal

from pydantic import BaseModel, Field

# photo: a real photo the picking model said shows the frame.
# ai: an AI picture, made because no real photo fitted; marked as AI in the credits.
# closest_photo: both AI tries failed, so the closest real photo was used (owner, 2026-12-03).
PictureKind = Literal["photo", "ai", "closest_photo"]


class PhotoCredit(BaseModel):
    """A real photo's credit (TASL), from its Openverse record."""

    title: str | None
    creator: str | None
    creator_url: str | None
    license: str  # Openverse's code: by, cc0 or pdm
    license_version: str | None
    license_url: str | None
    source_page: str | None  # Openverse's foreign_landing_url
    openverse_id: str


class FramePicture(BaseModel):
    frame_number: int  # 1-based, as the owner sees it
    file_name: str  # inside pictures/, e.g. frame-07.jpg
    kind: PictureKind
    focal_x: float = Field(ge=0.0, le=1.0)  # where the subject is, 0 = left edge
    focal_y: float = Field(ge=0.0, le=1.0)  # 0 = top edge
    credit: PhotoCredit | None  # set for real photos
    ai_model: str | None  # set for AI pictures
    search_phrases: list[str]


def closest_photo_note(frame_number: int) -> str:
    return f"Frame {frame_number}: closest photo used, not a perfect fit"
