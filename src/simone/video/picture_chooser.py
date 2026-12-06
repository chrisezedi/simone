"""The picking model (ADR 0036): for each frame it lists what the line names, writes the photo
searches, then looks at the candidate photos and picks the one that best shows the frame, with
a focal point for the crop, or says that none fits.

Every call goes through Simone's ``LLMClient`` (structured answers, its retry rules, and the
Langfuse OpenAI wrapper, so each shows under the video's trace), pinned by
``VIDEO_PICKING_PINS``.
"""

from collections.abc import Sequence
from typing import Protocol

from pydantic import BaseModel

from simone.llm.errors import StepName
from simone.video.film_frames import FilmFrame
from simone.video.frame_subjects import FrameSubjects, keep_only_subjects_the_script_names

NAME_SUBJECTS_SYSTEM_PROMPT = """\
You read one frame of a short vertical news or science video and list what its line names, so
real photos of those things can be looked up.

You get the frame's line (what the narrator says), the scene the scriptwriter described, and
the lines spoken before it in the same script.

subjects: only the people, organisations, places, events and products the line itself names.
Each has:
- name: the full name, as an encyclopedia would title it (e.g. "Jensen Huang", "Nvidia",
  "Taiwan", "2008 financial crisis", "GeForce RTX 5090").
- kind: person, organisation, place, event or product.
A pronoun ("he", "the company") counts only when it stands for a name said in an earlier line;
then list that name. Never add a person the line doesn't name, even one the topic suggests:
no leaders, founders, critics or spokespeople the narrator didn't name. Leave out general
things ("chips", "investors", "the government"). An empty list is a good answer.

era: "historical" when the line is about events before 2000, otherwise "modern"."""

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
You choose the photo for one frame of a short vertical (9:16) news or science video, or say
that none fits.

You get the narrator's line, the scene, what the line names (people, organisations, places,
events, products), and its era. The photos are numbered in the order they are given, starting
at 1.

Reject a photo, with a short reason in rejected_photos, when it has:
- a watermark, or stock or agency credit text (Getty, Bettmann, AP, Reuters, Alamy,
  Shutterstock, iStock and the like);
- large overlaid text, captions, a collage, a screenshot or a chart;
- signs of satire, editing or montage (a caricature, a pasted-in face, a meme, a parody);
- any recognisable person who isn't among the named people of this line, even if a named person
  is also in the photo. The one exception: a named person is clearly the main subject and the
  others are blurred or in the background. A line that names no person allows no recognisable
  person at all (crowds and people too far away to recognise are fine);
- a place or building that isn't the place the line is about: a landmark from a different city
  or country is rejected, even if it looks fitting. A plainly generic place (an office, a
  street, a factory floor) is fine;
- an archive or old-looking photo (black and white, faded colours, old film grain, period
  clothes, cars or shop fronts) when the era is modern;
- content unrelated to the line.

Of the photos left, pick the one that best shows what the narrator says: the named person,
place or thing if the line names one, otherwise the action itself or its subject. Prefer a
clear photo with one obvious subject.

none_fits: true when every photo was rejected, or when the best one is only loosely related.
A weak fit counts as none: the frame then gets another picture, which is better than a poor one.
best_photo_number: the photo you picked. When none fits, the least bad photo you didn't reject
(any number if you rejected them all).
focal_x and focal_y: where the subject is in the photo you picked, from 0 to 1, with 0, 0 the
top-left corner, so a tall crop keeps the subject in view."""


class PhotoSearches(BaseModel):
    search_phrase: str
    broader_search_phrase: str


class PhotoRejection(BaseModel):
    photo_number: int
    reason: str


class PhotoPick(BaseModel):
    rejected_photos: list[PhotoRejection]  # first, so the model reasons before it picks
    none_fits: bool
    best_photo_number: int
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

    def name_frame_subjects(self, frame: FilmFrame, earlier_lines: Sequence[str]) -> FrameSubjects:
        """What the frame's line names, keeping only names said in the line or before it."""
        earlier = "\n".join(line.strip() for line in earlier_lines if line.strip())
        named = self._model.structured(
            "name_frame_subjects",
            system=NAME_SUBJECTS_SYSTEM_PROMPT,
            user=f"Earlier lines:\n{earlier or '(none)'}\n\n{_describe_frame(frame)}",
            schema=FrameSubjects,
        )
        return FrameSubjects(
            subjects=keep_only_subjects_the_script_names(named.subjects, frame, earlier_lines),
            era=named.era,
        )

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

    def pick_photo(
        self, frame: FilmFrame, thumbnails: Sequence[str], subjects: FrameSubjects
    ) -> PhotoPick:
        """``thumbnails`` are data URLs, numbered from 1 in order. ``subjects`` are what the
        line names: the only real people a photo may show."""
        pick = self._model.structured(
            "pick_video_picture",
            system=PICK_SYSTEM_PROMPT,
            user=(
                f"{_describe_frame(frame)}\n{_describe_subjects(subjects)}\n"
                f"There are {len(thumbnails)} photos."
            ),
            schema=PhotoPick,
            images=thumbnails,
        )
        return PhotoPick(
            rejected_photos=pick.rejected_photos,
            none_fits=pick.none_fits,
            best_photo_number=pick.best_photo_number,
            focal_x=_between_0_and_1(pick.focal_x),
            focal_y=_between_0_and_1(pick.focal_y),
        )


def _describe_subjects(subjects: FrameSubjects) -> str:
    named = ", ".join(f"{subject.name} ({subject.kind})" for subject in subjects.subjects)
    return f"Named in this line: {named or 'nobody and nothing'}\nEra: {subjects.era}"


def _between_0_and_1(value: float) -> float:
    return min(max(value, 0.0), 1.0)
