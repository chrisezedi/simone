"""Cutting a long list of found photos to the ones worth a closer look, by their titles."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from pydantic import BaseModel

from agents.video.cards.photo_picking import PhotoPicker
from agents.video.cards.photo_shortlist import shortlist_photos
from agents.video.video_cost_ledger import CostLedger, CostLimitReachedError
from agents.video.wikimedia_client import CommonsFile
from core.costs import add_cost
from core.llm.client import StructuredResult
from core.llm.errors import StepName
from core.prompt_store import FetchedPrompt
from tests.video.cards.test_photo_picking import USAGE, FailingPicker, commons_photo

PROMPT = FetchedPrompt(name="video/shortlist_photos", version=1, text="Make the shortlist.")


@dataclass
class FakeShortlister:
    keep: list[int]
    requests: list[str] = field(default_factory=list)

    def structured_with_usage[T: BaseModel](
        self,
        step: StepName,
        *,
        system: str,
        user: str,
        schema: type[T],
        images: Sequence[str] = (),
    ) -> StructuredResult[T]:
        self.requests.append(user)
        add_cost("llm", 0.01)
        return StructuredResult(schema.model_validate({"keep": self.keep}), USAGE)


def shortlist(
    tmp_path: Path, picker: PhotoPicker, *, photo_count: int = 30, limit: float = 3.0
) -> list[int]:
    """The numbers of the photos kept."""
    files: list[CommonsFile] = [commons_photo(number) for number in range(photo_count)]
    kept = shortlist_photos(
        files,
        topic="How dams work",
        lines=["Water turns the turbine."],
        photo_search="dam turbine",
        picker=picker,
        prompt=PROMPT,
        ledger=CostLedger(tmp_path / "cost-ledger.json"),
        cost_limit_usd=limit,
    )
    return [files.index(file) for file in kept]


def test_the_chosen_photos_come_first_then_the_first_few_results(tmp_path: Path) -> None:
    picker = FakeShortlister([25, 1, 12])
    assert shortlist(tmp_path, picker) == [25, 1, 12, 0, 2]
    assert "Dam 29.jpg" in picker.requests[0] and "How dams work" in picker.requests[0]
    assert CostLedger(tmp_path / "cost-ledger.json").total_usd() == pytest.approx(0.01)


def test_at_most_ten_are_kept_with_room_for_the_first_few_results(tmp_path: Path) -> None:
    assert shortlist(tmp_path, FakeShortlister(list(range(10, 25)))) == [*range(10, 17), 0, 1, 2]


def test_numbers_that_dont_exist_and_repeats_are_ignored(tmp_path: Path) -> None:
    assert shortlist(tmp_path, FakeShortlister([99, -1, 7, 7])) == [7, 0, 1, 2]


def test_a_short_list_is_kept_whole_without_asking(tmp_path: Path) -> None:
    picker = FakeShortlister([])
    assert shortlist(tmp_path, picker, photo_count=10) == list(range(10))
    assert picker.requests == []


def test_when_opus_cant_answer_the_first_results_are_used(tmp_path: Path) -> None:
    assert shortlist(tmp_path, FailingPicker("bad_request")) == list(range(10))


def test_the_cost_limit_is_checked_before_asking(tmp_path: Path) -> None:
    with pytest.raises(CostLimitReachedError):
        shortlist(tmp_path, FakeShortlister([]), limit=0.001)
