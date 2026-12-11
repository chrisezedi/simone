"""The Commons photos of a named subject (a named person in a 3D video), best first.

For each named subject (at most 3), Wikidata gives its id (QID). Its candidates are then, in
order: every subject's own image (P18), then, for people only, files Commons marks as depicting
them (a few each), and only when none of those passes, an organisation's logo (P154).

Only people use the depicts search: for a company, place or event it mostly finds photos of
someone at it (a TechCrunch event gave "Douglas Leone in 2013"). And a person's depicts result
must show them alone: its title must name them, and neither its title ("Jensen huang and ro
khanna") nor its categories ("Ro Khanna in 2026") may name anyone else. These are simple text
rules; the still check is the backstop for people they miss.

Each file must also pass the rules in ``commons_file_problem`` (licence, restrictions, satire
categories, the modern-date rule) before it is used; the ones that fail are listed with their
reason for the trace.

Wikidata or Commons being down is not fatal: no candidates come back, so the person is shown
as a stand-in.
"""

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

from agents.video.frame_subjects import Era, FrameSubjects, SubjectKind
from agents.video.photo_credit import PhotoCredit
from agents.video.wikimedia_client import (
    DEPICTS_SEARCH_RESULTS,
    GENERIC_PHOTO_RESULTS,
    CommonsFile,
    DownloadedFile,
    ImageProperty,
    WikidataEntity,
    WikimediaUnavailableError,
    commons_file_problem,
)

logger = logging.getLogger(__name__)

MAX_SUBJECTS_LOOKED_UP = 3
SHORTEST_NAME_WORD = 3
# "and", "with", "meets" or "&" joining two people in a file's title. Lowercase or Title Case
# only: an all-caps "AND" is part of a name such as "COMMITTEE ON BANKING, HOUSING, AND URBAN
# AFFAIRS".
JOINS_TWO_PEOPLE = re.compile(r"\b(?:and|And|with|With|meets|Meets)\b|&")
# Commons files people by year: "Ro Khanna in 2026", "Shigeru Ishiba in April 2025". Two to
# three capitalised words, so "Beijing in 2026" and "Washington, D.C. in 2026" don't count.
PERSON_IN_YEAR_CATEGORY = re.compile(
    r"([A-Z][\w.'-]*(?: [A-Z][\w.'-]*){1,2}) in (?:[A-Z][a-z]+ )?\d{4}"
)


class NamedThingLibrary(Protocol):
    """Wikidata and Commons (``WikimediaClient``); tests pass a fake."""

    def find_entity(self, name: str, kind: SubjectKind) -> WikidataEntity | None: ...
    def find_entity_described_as(self, name: str, what_it_is: str) -> WikidataEntity | None: ...
    def image_files(self, qid: str, image_property: ImageProperty) -> list[str]: ...
    def file_details(
        self, file_names: Sequence[str], *, logos: bool = False
    ) -> list[CommonsFile]: ...
    def files_depicting(
        self, qid: str, limit: int = DEPICTS_SEARCH_RESULTS
    ) -> list[CommonsFile]: ...
    def photos_of(
        self, search_words: str, limit: int = GENERIC_PHOTO_RESULTS
    ) -> list[CommonsFile]: ...
    def download(self, url: str) -> DownloadedFile | None: ...


@dataclass(frozen=True)
class CommonsCandidate:
    file: CommonsFile
    qid: str | None  # the named thing it was found for; None for a photo of something generic
    must_show_only: str | None = None  # a depicts result for a person: must show them alone


@dataclass
class CommonsSearchResult:
    candidates: list[CommonsCandidate] = field(default_factory=list)
    qid_by_name: dict[str, str] = field(default_factory=dict)
    rejected: list[str] = field(default_factory=list)  # "File:...: why", for the trace
    titles_seen: set[str] = field(default_factory=set)  # a file found twice is judged once


def commons_photos_of(
    subjects: FrameSubjects, commons: NamedThingLibrary, used_photo_keys: set[str]
) -> CommonsSearchResult:
    """The candidates that pass the rules, best first, never one another frame already uses."""
    result = CommonsSearchResult()
    try:
        _search(subjects, commons, used_photo_keys, result)
    except WikimediaUnavailableError:
        logger.warning("Wikidata or Commons didn't answer; no photo candidates")
    return result


def _search(
    subjects: FrameSubjects,
    commons: NamedThingLibrary,
    used_photo_keys: set[str],
    result: CommonsSearchResult,
) -> None:
    found: list[tuple[str, SubjectKind, str]] = []
    for subject in subjects.subjects[:MAX_SUBJECTS_LOOKED_UP]:
        entity = commons.find_entity(subject.name, subject.kind)
        if entity is not None:
            result.qid_by_name[subject.name] = entity.qid
            found.append((subject.name, subject.kind, entity.qid))
    own_images = [
        CommonsCandidate(file, qid)
        for _, _, qid in found
        for file in commons.file_details(commons.image_files(qid, "P18"))
    ]
    depicting_people = [
        CommonsCandidate(file, qid, must_show_only=name)
        for name, kind, qid in found
        if kind == "person"
        for file in commons.files_depicting(qid)
    ]
    _keep_passing(own_images + depicting_people, subjects.era, used_photo_keys, result)
    if result.candidates:
        return
    logos = [
        CommonsCandidate(file, qid)
        for _, kind, qid in found
        if kind == "organisation"
        for file in commons.file_details(commons.image_files(qid, "P154"), logos=True)
    ]
    _keep_passing(logos, subjects.era, used_photo_keys, result)


def commons_photo_credit(candidate: CommonsCandidate) -> PhotoCredit:
    """The credit (TASL) of a Commons photo, from its file page."""
    file = candidate.file
    return PhotoCredit(
        title=_commons_title(file.title),
        creator=file.artist,
        creator_url=None,
        license=file.licence_name,
        license_version=None,
        license_url=file.licence_url,
        source_page=file.page_url,
        source="wikimedia",
        commons_file=file.title,
        wikidata_qid=candidate.qid,
    )


def _commons_title(file_title: str) -> str:
    """ "File:Jensen Huang at Stanford.jpg" -> "Jensen Huang at Stanford"."""
    name = file_title.removeprefix("File:")
    stem, dot, _ = name.rpartition(".")
    return stem if dot else name


def another_person_in(file: CommonsFile, person_name: str) -> str | None:
    """Why a depicts result for ``person_name`` may show someone else, or ``None``."""
    name_words = {
        word
        for word in re.findall(r"\w+", person_name.casefold())
        if len(word) >= SHORTEST_NAME_WORD
    }
    title = file.title.removeprefix("File:")
    title_words = set(re.findall(r"\w+", title.casefold()))
    if not name_words & title_words:
        return f"its title doesn't name {person_name}"
    if JOINS_TWO_PEOPLE.search(title):
        return f"its title shows {person_name} with someone else"
    for category in file.categories:
        person = PERSON_IN_YEAR_CATEGORY.fullmatch(category.strip())
        if person is None:
            continue
        category_words = set(re.findall(r"\w+", person.group(1).casefold()))
        if not name_words & category_words:
            return f"its categories name someone else: {person.group(1)}"
    return None


def _keep_passing(
    candidates: Sequence[CommonsCandidate],
    era: Era,
    used_photo_keys: set[str],
    result: CommonsSearchResult,
) -> None:
    for candidate in candidates:
        title = candidate.file.title
        if title in result.titles_seen or title in used_photo_keys:
            continue
        result.titles_seen.add(title)
        problem = commons_file_problem(candidate.file, era)
        if problem is None and candidate.must_show_only is not None:
            problem = another_person_in(candidate.file, candidate.must_show_only)
        if problem is None:
            result.candidates.append(candidate)
        else:
            result.rejected.append(f"{title}: {problem}")
