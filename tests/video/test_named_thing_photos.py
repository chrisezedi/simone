"""The check that keeps other people out of a named person's Commons depicts results: the file's
title must name the person, and neither its title nor its categories may name someone else.
Titles and categories come from real Commons files (the recorded depicts search for Jensen
Huang, and the files the owner saw in the first videos)."""

import json
from pathlib import Path

import pytest

from simone.video.named_thing_photos import another_person_in
from simone.video.wikimedia_client import CommonsFile

FIXTURES = Path(__file__).parent / "fixtures"


def commons_file(title: str, categories: list[str] | None = None) -> CommonsFile:
    return CommonsFile(
        title=title,
        page_url="https://commons.wikimedia.org/wiki/x",
        picture_url="https://upload.wikimedia.org/x.jpg",
        width=1080,
        height=1440,
        mime="image/jpeg",
        artist=None,
        licence_name="CC BY 4.0",
        licence_url=None,
        restrictions="",
        categories=categories or [],
        date_taken=None,
        is_logo=False,
    )


@pytest.mark.parametrize(
    "title",
    [
        "File:Jensen huang stanford 2026-04-30 008.jpg",
        "File:Jensen Huang at the “U.S. Leadership in AI” discussion, "
        "Stanford University, 2026.jpg",
        "File:Jensen Huang testifying before the COMMITTEE ON BANKING, HOUSING, AND URBAN "
        "AFFAIRS (3 December 2026).jpg",  # an all-caps committee name isn't another person
        "File:Jen-Hsun Huang (cropped).jpg",  # his other name shares "Huang"
    ],
)
def test_a_photo_of_him_alone_passes(title: str) -> None:
    file = commons_file(title, ["Jen-Hsun Huang in 2026", "Stanford University"])
    assert another_person_in(file, "Jensen Huang") is None


@pytest.mark.parametrize(
    "title",
    [
        "File:P20260513DT-0328 President Donald J. Trump participates in an arrival ceremony at "
        "Beijing International Airport.jpg",
        "File:Douglas Leone in 2013.jpg",
    ],
)
def test_a_title_that_doesnt_name_him_is_rejected(title: str) -> None:
    problem = another_person_in(commons_file(title), "Jensen Huang")
    assert problem is not None and "doesn't name Jensen Huang" in problem


@pytest.mark.parametrize(
    "title",
    [
        "File:Jensen huang and ro khanna stanford 2026-04-09 001.jpg",
        "File:Jen-Hsun Huang meets Shigeru Ishiba.jpg",
        "File:Jensen Huang With Lisa Su.jpg",
        "File:Huang & Musk.jpg",
    ],
)
def test_a_title_joining_him_to_someone_else_is_rejected(title: str) -> None:
    problem = another_person_in(commons_file(title), "Jensen Huang")
    assert problem is not None and "with someone else" in problem


def test_a_category_naming_another_person_is_rejected() -> None:
    file = commons_file(
        "File:Jensen huang stanford 2026-04-09 011.jpg",
        ["Jen-Hsun Huang in 2026", "Ro Khanna in 2026"],
    )
    problem = another_person_in(file, "Jensen Huang")
    assert problem is not None and "Ro Khanna" in problem


@pytest.mark.parametrize(
    "category",
    [
        "Shigeru Ishiba in April 2025",
        "Elon Musk in 2026",
    ],
)
def test_person_in_year_categories_with_a_month_or_without(category: str) -> None:
    file = commons_file("File:Jensen Huang 1.jpg", [category])
    assert another_person_in(file, "Jensen Huang") is not None


@pytest.mark.parametrize(
    "category",
    [
        "Prime Minister's Official Residence (Japan) in 2025",
        "Washington, D.C. in 2026",
        "Beijing in 2026",
        "China photographs taken on 2026-05-13",
        "Media needing categories as of 2 December 2026",
    ],
)
def test_places_and_housekeeping_categories_pass(category: str) -> None:
    file = commons_file("File:Jensen Huang 1.jpg", [category])
    assert another_person_in(file, "Jensen Huang") is None


def test_on_the_recorded_search_only_photos_of_him_alone_pass() -> None:
    recorded = json.loads((FIXTURES / "commons_depicts_search_jensen_huang.json").read_text())
    titles_left = []
    for page in recorded["query"]["pages"]:
        metadata = page["imageinfo"][0]["extmetadata"]
        categories = metadata.get("Categories", {}).get("value", "").split("|")
        if another_person_in(commons_file(page["title"], categories), "Jensen Huang") is None:
            titles_left.append(page["title"])
    assert not any("Trump" in t or "khanna" in t or "Ishiba" in t for t in titles_left)
    assert any("COMMITTEE ON BANKING" in t for t in titles_left)
    assert any("Stanford University, 2026" in t for t in titles_left)
