"""Real clips for editorial-stack cards: gathering wide candidates from the sources in order,
Opus's pick, the saved clip and still, and a source that stops answering being dropped."""

from dataclasses import dataclass, field
from pathlib import Path

import pytest

from agents.video.cards.real_card_clips import (
    PICK_REAL_CLIP_STEP,
    FoundRealClip,
    NoRealClip,
    RealClipPick,
    find_real_clip,
)
from agents.video.cards.real_clip_sources import (
    RealClip,
    RealClipSource,
    RealClipSourceUnavailableError,
)
from agents.video.photo_credit import PhotoCredit
from agents.video.video_cost_ledger import CostLedger
from core.prompt_store import FetchedPrompt
from tests.video.cards.test_ai_card_images import FakeChecker

PROMPT = FetchedPrompt(name="video/pick_real_clip", version=1, text="Pick the clip.")


def real_clip(
    key: str, *, seconds: float = 12.0, width: int = 1920, height: int = 1080
) -> RealClip:
    return RealClip(
        key=key,
        description=f"Cat on a sofa ({key})",
        seconds=seconds,
        width=width,
        height=height,
        credit=PhotoCredit(
            title=f"Cat on a sofa ({key})",
            creator="Jane Doe",
            creator_url=None,
            license="CC0",
            license_version=None,
            license_url=None,
            source_page=f"https://commons.wikimedia.org/wiki/{key}",
            source="wikimedia",
            commons_file=key,
        ),
    )


@dataclass
class FakeSource:
    results: dict[str, list[RealClip]] = field(default_factory=dict)
    unavailable: bool = False
    searches: list[str] = field(default_factory=list)
    saved: list[str] = field(default_factory=list)

    def search_clips(self, words: str) -> list[RealClip]:
        self.searches.append(words)
        if self.unavailable:
            raise RealClipSourceUnavailableError("busy")
        return self.results.get(words, [])

    def preview(self, clip: RealClip) -> bytes | None:
        return f"strip of {clip.key}".encode()

    def save_mp4(self, clip: RealClip, path: Path) -> bool:
        self.saved.append(clip.key)
        path.write_bytes(f"mp4 of {clip.key}".encode())
        return True


@dataclass
class StillTaker:
    seconds: list[float] = field(default_factory=list)

    def __call__(self, clip_path: Path, seconds: float) -> bytes | None:
        self.seconds.append(seconds)
        return b"still"


def pick(number: int) -> RealClipPick:
    return RealClipPick(pick=number, why="The cat is clear.")


def find(
    tmp_path: Path,
    sources: list[RealClipSource],
    checker: FakeChecker,
    *,
    named: str | None = None,
    leave_out: set[str] | None = None,
    stills: StillTaker | None = None,
) -> FoundRealClip | NoRealClip:
    return find_real_clip(
        topic="Why cats purr",
        searches=["cat relaxing on sofa", "cat sofa"],
        lines=["A cat purrs when it is relaxed."],
        photo_search="cat relaxing on sofa",
        named_place_or_person=named,
        card_seconds=5.0,
        sources=sources,
        picker=checker,
        prompt=PROMPT,
        still_at=stills or StillTaker(),
        ledger=CostLedger(tmp_path / "cost-ledger.json"),
        cost_limit_usd=3.0,
        pictures_dir=tmp_path,
        file_stem="sofa",
        leave_out=leave_out or set(),
        most_clip_seconds=20.0,
    )


def test_the_picked_clip_is_saved_with_the_still_where_the_card_stops_it(tmp_path: Path) -> None:
    source = FakeSource(results={"cat relaxing on sofa": [real_clip("a"), real_clip("b")]})
    checker = FakeChecker([pick(1)])
    stills = StillTaker()
    found = find(tmp_path, [source], checker, stills=stills)
    assert isinstance(found, FoundRealClip)
    assert found.clip.key == "b" and (found.clip_file, found.still_file) == ("sofa.mp4", "sofa.jpg")
    assert (tmp_path / "sofa.mp4").read_bytes() == b"mp4 of b"
    assert (tmp_path / "sofa.jpg").read_bytes() == b"still"
    assert stills.seconds == [pytest.approx(4.9)]  # the card is 5 s, the clip 12 s
    assert checker.steps == [PICK_REAL_CLIP_STEP]
    assert len(checker.images[0]) == 2
    assert '"described_as": "Cat on a sofa (a)"' in checker.requests[0]


def test_a_long_clip_is_kept_at_most_its_cut_length(tmp_path: Path) -> None:
    source = FakeSource(results={"cat relaxing on sofa": [real_clip("a", seconds=90.0)]})
    found = find(tmp_path, [source], FakeChecker([pick(0)]))
    assert isinstance(found, FoundRealClip) and found.clip_seconds == 20.0


def test_sources_are_tried_in_order_and_searches_fill_up_the_candidates(tmp_path: Path) -> None:
    commons = FakeSource(results={"cat sofa": [real_clip("a")]})
    pexels = FakeSource(results={"cat relaxing on sofa": [real_clip("p")]})
    checker = FakeChecker([pick(1)])
    found = find(tmp_path, [commons, pexels], checker)
    assert commons.searches == ["cat relaxing on sofa", "cat sofa"]
    assert isinstance(found, FoundRealClip) and found.clip.key == "p"
    assert pexels.saved == ["p"]


def test_short_narrow_and_already_played_clips_are_left_out(tmp_path: Path) -> None:
    source = FakeSource(
        results={
            "cat relaxing on sofa": [
                real_clip("short", seconds=2.0),
                real_clip("tall", width=1080, height=1920),
                real_clip("played"),
                real_clip("good"),
            ]
        }
    )
    checker = FakeChecker([pick(0)])
    found = find(tmp_path, [source], checker, leave_out={"played"})
    assert isinstance(found, FoundRealClip) and found.clip.key == "good"


def test_no_fitting_clip_asks_opus_nothing(tmp_path: Path) -> None:
    checker = FakeChecker([])
    assert find(tmp_path, [FakeSource()], checker) == NoRealClip("no fitting real video")
    assert checker.steps == []


def test_a_pick_of_none_leaves_the_card_to_the_photos(tmp_path: Path) -> None:
    source = FakeSource(results={"cat relaxing on sofa": [real_clip("a")]})
    assert find(tmp_path, [source], FakeChecker([pick(-1)])) == NoRealClip(
        "Opus picked none of the videos"
    )
    assert not (tmp_path / "sofa.mp4").exists()


def test_the_pick_is_told_the_place_the_clip_must_be(tmp_path: Path) -> None:
    source = FakeSource(results={"cat relaxing on sofa": [real_clip("a")]})
    checker = FakeChecker([pick(-1)])
    find(tmp_path, [source], checker, named="Baarle-Nassau")
    assert "<must_be>\nBaarle-Nassau\n</must_be>" in checker.requests[0]


def test_a_source_that_stops_answering_is_dropped_and_the_next_one_used(tmp_path: Path) -> None:
    busy = FakeSource(unavailable=True)
    pexels = FakeSource(results={"cat relaxing on sofa": [real_clip("p")]})
    sources: list[RealClipSource] = [busy, pexels]
    found = find(tmp_path, sources, FakeChecker([pick(0)]))
    assert isinstance(found, FoundRealClip)
    assert sources == [pexels]
