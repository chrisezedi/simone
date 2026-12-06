"""What was chosen for each frame's picture, saved next to it as ``pictures/frame-NN.json``.

Everything the later steps need comes from here, so a retry never has to search again: the
picture's file, where the tall crop centres (the focal point), and its credit.
"""

from typing import Literal

from pydantic import BaseModel, Field

# photo: a real photo the picking model said shows the frame (from Commons or Openverse).
# ai: an AI picture, made because no real photo fitted; marked as AI in the credits.
# reused: both AI tries failed, so the previous frame's picture is shown again (owner,
#   2026-12-04: better than a poor fit).
# closest_photo: frame 1 has no previous picture, so the closest real photo was used.
PictureKind = Literal["photo", "ai", "closest_photo", "reused"]
# wikimedia: found through what the line names (Wikidata and Commons); openverse: a search.
PhotoSource = Literal["openverse", "wikimedia"]


class PhotoCredit(BaseModel):
    """A real photo's credit (TASL), from its Openverse record or its Commons file page.

    Credits saved before Commons was a source have no ``source``: they read as Openverse."""

    title: str | None
    creator: str | None
    creator_url: str | None
    license: str  # Openverse's code (by, cc0 or pdm), or Commons' name (e.g. "CC BY 4.0")
    license_version: str | None  # Openverse only: Commons' name includes the version
    license_url: str | None
    source_page: str | None  # Openverse's foreign_landing_url, or the Commons file page
    source: PhotoSource = "openverse"
    openverse_id: str | None = None
    commons_file: str | None = None  # "File:..." on Commons
    wikidata_qid: str | None = None  # the named thing the photo was found for

    @property
    def photo_key(self) -> str:
        """Tells one photo from another, so no photo is used for two frames."""
        return self.commons_file or self.openverse_id or self.source_page or ""


class FramePicture(BaseModel):
    frame_number: int  # 1-based, as the owner sees it
    file_name: str  # inside pictures/, e.g. frame-07.jpg
    kind: PictureKind
    focal_x: float = Field(ge=0.0, le=1.0)  # where the subject is, 0 = left edge
    focal_y: float = Field(ge=0.0, le=1.0)  # 0 = top edge
    credit: PhotoCredit | None  # set for real photos
    ai_model: str | None  # set for AI pictures
    search_phrases: list[str]  # the Openverse searches, or the named subjects for Commons
    reused_from_frame: int | None = None  # set for a reused picture


def closest_photo_note(frame_number: int) -> str:
    return f"Frame {frame_number}: closest photo used, not a perfect fit"


def reused_picture_note(frame_number: int, from_frame: int) -> str:
    return f"Frame {frame_number}: nothing fitted, so frame {from_frame}'s picture is shown again"
