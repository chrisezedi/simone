"""The picking model (ADR 0036): for each frame it writes the photo searches, then looks at the
candidate photos and picks the one that best shows the frame, with a focal point for the crop.

Both calls go through Simone's ``LLMClient`` (structured answers, its retry rules, and the
Langfuse OpenAI wrapper, so each shows under the video's trace), pinned by
``VIDEO_PICKING_PINS``.
"""

from collections.abc import Sequence
from typing import Protocol

from pydantic import BaseModel

from simone.llm.errors import StepName
from simone.video.film_frames import FilmFrame

SEARCH_SYSTEM_PROMPT = """\
You find real photographs for the frames of a short vertical science video.

For one frame you get what the narrator says and the scene the scriptwriter described. The
scene may describe a graphic (a map, a label, a number, an arrow). A photo can't show those, so
aim at the real-world subject the narrator is talking about: people, places, animals, objects
and what they are doing.

Write two searches for a library of Creative Commons photos:
- search_phrase: 2 to 4 plain words naming concrete things a photographer could have captured,
  ideally the action, e.g. "cat pushing glass" or "Lagos market crowd".
- broader_search_phrase: 1 or 2 words, broader, used when the first finds too little, e.g.
  "cat table" or "Lagos market".

No quotation marks, no punctuation, no words about graphics, maps or labels."""

PICK_SYSTEM_PROMPT = """\
You choose the photo for one frame of a short vertical (9:16) video.

The photos are numbered in the order they are given, starting at 1. Pick the one that best
shows what the narrator says in this frame: the action itself if a photo shows it, otherwise
its subject. Prefer a clear photo with one obvious subject. Avoid photos with prominent text,
watermarks, logos, collages or screenshots.

best_photo_shows_the_frame: true only if a viewer hearing the line would find the photo a
natural match. False if it is off-topic, misleading or only loosely related.

focal_x and focal_y: where the subject is in the photo you picked, from 0 to 1, with 0, 0 the
top-left corner, so a tall crop keeps the subject in view."""


class PhotoSearches(BaseModel):
    search_phrase: str
    broader_search_phrase: str


class PhotoPick(BaseModel):
    best_photo_number: int
    best_photo_shows_the_frame: bool
    focal_x: float
    focal_y: float


class StructuredModelWithPictures(Protocol):
    """The one method of Simone's ``LLMClient`` the picker uses (tests pass a fake)."""

    def structured[T: BaseModel](
        self,
        step: StepName,
        *,
        system: str,
        user: str,
        schema: type[T],
        images: Sequence[str] = (),
    ) -> T: ...


def _describe_frame(frame: FilmFrame) -> str:
    return f"Narrator: {frame.voiceover.strip()}\nScene: {frame.scene.strip()}"


class ModelPictureChooser:
    """Writes each frame's photo searches and picks its photo. Raises ``LLMCallError``."""

    def __init__(self, model: StructuredModelWithPictures) -> None:
        self._model = model

    def write_photo_searches(self, frame: FilmFrame) -> PhotoSearches:
        searches = self._model.structured(
            "write_photo_search",
            system=SEARCH_SYSTEM_PROMPT,
            user=_describe_frame(frame),
            schema=PhotoSearches,
        )
        return PhotoSearches(
            search_phrase=searches.search_phrase.strip(),
            broader_search_phrase=searches.broader_search_phrase.strip(),
        )

    def pick_photo(self, frame: FilmFrame, thumbnails: Sequence[str]) -> PhotoPick:
        """``thumbnails`` are data URLs, numbered from 1 in order."""
        pick = self._model.structured(
            "pick_video_picture",
            system=PICK_SYSTEM_PROMPT,
            user=f"{_describe_frame(frame)}\nThere are {len(thumbnails)} photos.",
            schema=PhotoPick,
            images=thumbnails,
        )
        return PhotoPick(
            best_photo_number=pick.best_photo_number,
            best_photo_shows_the_frame=pick.best_photo_shows_the_frame,
            focal_x=_between_0_and_1(pick.focal_x),
            focal_y=_between_0_and_1(pick.focal_y),
        )


def _between_0_and_1(value: float) -> float:
    return min(max(value, 0.0), 1.0)
