"""What the Wikidata and Commons search is asked to find: named subjects (a named person, for
a 3D video) and whether they belong to now or the past."""

from typing import Literal

from pydantic import BaseModel, field_validator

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
