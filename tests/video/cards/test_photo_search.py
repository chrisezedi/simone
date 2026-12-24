"""Searching for a card's photos: Exa's pages on Commons first, Commons' own search as backup."""

from dataclasses import dataclass, field

import pytest
from exa_py import Exa

from agents.video.cards.photo_search import (
    EXA_RESULTS,
    ExaFirstPhotoLibrary,
    ExaPhotoPages,
    PhotoPagesUnavailableError,
    commons_file_title,
)
from agents.video.wikimedia_client import CommonsFile, WikimediaUnavailableError
from core.costs import metered
from tests.video.cards.test_photo_picking import FakeCommons, commons_photo


@dataclass
class CommonsWithDetails(FakeCommons):
    files: dict[str, CommonsFile] = field(default_factory=dict)

    def file_details(self, file_names: list[str]) -> list[CommonsFile]:
        return [self.files[name] for name in file_names if name in self.files]


@dataclass
class FakePages:
    addresses: list[str] = field(default_factory=list)
    unavailable: bool = False

    def addresses_for(self, search_words: str) -> list[str]:
        if self.unavailable:
            raise PhotoPagesUnavailableError("ValueError")
        return self.addresses


def page_of(number: int) -> str:
    return f"https://commons.wikimedia.org/wiki/File:Dam_{number}.jpg"


def commons(*photos: CommonsFile) -> CommonsWithDetails:
    return CommonsWithDetails(
        results={"dam": [commons_photo(9)]}, files={photo.title: photo for photo in photos}
    )


def test_exas_photo_pages_are_used_in_order_without_commons_own_search() -> None:
    library = commons(commons_photo(1), commons_photo(2))
    addresses = [
        page_of(2),
        "https://commons.wikimedia.org/wiki/Category:Dams",
        page_of(1),
        page_of(2),
    ]
    found = ExaFirstPhotoLibrary(library, FakePages(addresses)).photos_of("dam")
    assert [file.title for file in found] == ["File:Dam 2.jpg", "File:Dam 1.jpg"]
    assert library.searches == []


@pytest.mark.parametrize(
    "pages",
    [
        FakePages(unavailable=True),
        FakePages(),
        FakePages([page_of(3)]),  # a licence the rules forbid
    ],
)
def test_commons_own_search_is_the_backup(pages: FakePages) -> None:
    library = commons(commons_photo(3, licence_name="CC BY-NC 4.0"))
    found = ExaFirstPhotoLibrary(library, pages).photos_of("dam")
    assert [file.title for file in found] == ["File:Dam 9.jpg"]


@pytest.mark.parametrize(
    ("address", "title"),
    [
        ("https://commons.wikimedia.org/wiki/File:Mus%C3%A9e_1.jpg", "File:Musée 1.jpg"),
        ("https://commons.wikimedia.org/wiki/Category:Dams", None),
        ("https://example.com/wiki/File:Dam.jpg", None),
    ],
)
def test_only_a_commons_photo_page_has_a_title(address: str, title: str | None) -> None:
    assert commons_file_title(address) == title


def test_a_busy_backup_search_counts_as_nothing_found_only_when_exa_answered() -> None:
    busy = CommonsWithDetails(unavailable=True)
    assert ExaFirstPhotoLibrary(busy, FakePages()).photos_of("dam") == []
    with pytest.raises(WikimediaUnavailableError):
        ExaFirstPhotoLibrary(busy, FakePages(unavailable=True)).photos_of("dam")


def test_exa_is_asked_only_for_commons_pages_and_its_cost_is_counted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Through the real Exa package, with only its network call replaced."""
    asked: list[tuple[str, dict[str, object]]] = []

    def answer(
        self: Exa, endpoint: str, data: dict[str, object], **options: object
    ) -> dict[str, object]:
        asked.append((endpoint, data))
        return {
            "requestId": "r1",
            "results": [{"url": page_of(1), "id": "1"}, {"url": page_of(2), "id": "2"}],
            "costDollars": {"total": 0.022},
        }

    monkeypatch.setattr(Exa, "request", answer)
    with metered() as meter:
        assert ExaPhotoPages("any-key").addresses_for("dam") == [page_of(1), page_of(2)]
    assert meter.summary()["exa"] == pytest.approx(0.022)
    endpoint, sent = asked[0]
    assert endpoint == "/search"
    assert sent["query"] == "photo of dam" and sent["type"] == "auto"
    assert sent["includeDomains"] == ["commons.wikimedia.org"]
    assert sent["numResults"] == EXA_RESULTS
    assert "contents" not in sent
