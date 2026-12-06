"""What one frame's line names: the people, organisations, places, events and products, and
whether the line is about now or the past.

The picking model lists them (``ModelPictureChooser.name_frame_subjects``); the names then lead
the picture search to Wikidata and Wikimedia Commons, where a named person's real photo can be
found. A real person may appear only when the line names them, so the model's list is checked
here too: a subject whose name appears nowhere in the line or the script before it is dropped.
"""

import re
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, field_validator

from simone.video.film_frames import FilmFrame

SubjectKind = Literal["person", "organisation", "place", "event", "product", "other"]
Era = Literal["modern", "historical"]

# What the model may call a kind, read as one of ours (anything else is "other").
KIND_BY_WORD: dict[str, SubjectKind] = {
    "person": "person",
    "people": "person",
    "organisation": "organisation",
    "organization": "organisation",
    "company": "organisation",
    "place": "place",
    "location": "place",
    "event": "event",
    "product": "product",
}
SHORTEST_NAME_WORD = 3  # "of", "AI" and the like are too short to show a name was said


class NamedSubject(BaseModel):
    name: str
    kind: SubjectKind

    @field_validator("kind", mode="before")
    @classmethod
    def _read_kind(cls, value: object) -> SubjectKind:
        word = str(value).strip().casefold()
        return KIND_BY_WORD.get(word, "other")


class FrameSubjects(BaseModel):
    subjects: list[NamedSubject]
    era: Era


def keep_only_subjects_the_script_names(
    subjects: Sequence[NamedSubject], frame: FilmFrame, earlier_lines: Sequence[str]
) -> list[NamedSubject]:
    """The named people, organisations, places, events and products whose name (or a word of
    it, such as a surname) is in the frame's line or an earlier line, once each. An earlier
    line is allowed because "he" may stand for a name said before; a name said nowhere was
    added by the model, so it is dropped. A general thing (kind "other") is dropped too."""
    script_so_far = " ".join([*earlier_lines, frame.voiceover]).casefold()
    kept: list[NamedSubject] = []
    seen_names: set[str] = set()
    for subject in subjects:
        name = subject.name.strip()
        if subject.kind == "other":
            continue  # a general thing ("cat"), not something the line names
        if not name or name.casefold() in seen_names:
            continue
        if _is_named_in(name, script_so_far):
            kept.append(NamedSubject(name=name, kind=subject.kind))
            seen_names.add(name.casefold())
    return kept


def _is_named_in(name: str, text: str) -> bool:
    if name.casefold() in text:
        return True
    words = [
        word for word in re.findall(r"\w+", name.casefold()) if len(word) >= SHORTEST_NAME_WORD
    ]
    return any(re.search(rf"\b{re.escape(word)}\b", text) for word in words)
