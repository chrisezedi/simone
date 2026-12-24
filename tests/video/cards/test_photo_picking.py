"""Photo picking for editorial-stack cards: which Commons photos become candidates (JPEG,
licence-clean, shaped for the 920x640 card), how they are shrunk, and the paid Opus pick."""

import base64
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from pydantic import BaseModel

from agents.video.cards.photo_picking import (
    PICK_PHOTO_STEP,
    CardPhotoCandidate,
    PhotoPick,
    PhotoPickUnavailableError,
    card_photo_candidates,
    fit_tall_photo_to_the_card,
    fits_an_editorial_card,
    name_the_photo_must_show,
    pick_card_photo,
    pick_request,
    shrink_to_candidate_width,
    simpler_photo_search,
)
from agents.video.video_cost_ledger import CostLedger, CostLimitReachedError
from agents.video.video_steps import VideoStepError
from agents.video.wikimedia_client import (
    GENERIC_PHOTO_RESULTS,
    CommonsFile,
    DownloadedFile,
    WikimediaUnavailableError,
)
from core.costs import add_cost
from core.llm.client import StructuredResult, Usage
from core.llm.errors import ErrorKind, LLMCallError, StepName
from core.prompt_store import FetchedPrompt

PROMPT = FetchedPrompt(name="video/pick_photo", version=1, text="Pick the photo.")
USAGE = Usage(
    model="anthropic/claude-opus-5.5",
    prompt_tokens=1000,
    completion_tokens=100,
    total_tokens=1100,
    is_byok=True,
    reported_cost=0.0,
    upstream_cost=0.04,
    cost_usd=0.04,
)


def commons_photo(number: int, **changes: object) -> CommonsFile:
    """A landscape JPEG (1.5 wide) that passes every licence rule; tests change one thing."""
    base = CommonsFile(
        title=f"File:Dam {number}.jpg",
        page_url=f"https://commons.wikimedia.org/wiki/File:Dam_{number}.jpg",
        picture_url=f"https://upload.wikimedia.org/dam-{number}.jpg",
        width=1080,
        height=720,
        mime="image/jpeg",
        artist="Jane Smith",
        licence_name="CC BY 4.0",
        licence_url="https://creativecommons.org/licenses/by/4.0",
        restrictions="",
        categories=["Dams in Nevada"],
        date_taken="2019-06-01",
        is_logo=False,
        description=f"Dam number {number}, seen from downstream",
    )
    return base.model_copy(update=changes)


@dataclass
class FakeCommons:
    """Search results per search words, and a downloaded photo per URL (``None``: it fails)."""

    results: dict[str, list[CommonsFile]] = field(default_factory=dict)
    downloads: dict[str, bytes | None] = field(default_factory=dict)
    unavailable: bool = False  # every call says Commons didn't answer
    searches: list[str] = field(default_factory=list)
    downloaded: list[str] = field(default_factory=list)

    def photos_of(self, search_words: str, limit: int = GENERIC_PHOTO_RESULTS) -> list[CommonsFile]:
        self.searches.append(search_words)
        if self.unavailable:
            raise WikimediaUnavailableError("status 503")
        return self.results.get(search_words, [])[:limit]

    def download_photo(self, url: str) -> DownloadedFile | None:
        self.downloaded.append(url)
        if self.unavailable:
            raise WikimediaUnavailableError("download status 429")
        data = self.downloads.get(url, f"photo of {url}".encode())
        return None if data is None else DownloadedFile(data=data, content_type="image/jpeg")


def fake_shrink(photo: bytes) -> bytes:
    return b"small " + photo


@dataclass
class FakePicker:
    """Answers each pick in turn, costing ``cost_usd`` each; remembers what it was sent."""

    picks: list[PhotoPick]
    cost_usd: float = 0.04
    calls: list[tuple[StepName, str, str, list[str]]] = field(default_factory=list)

    def structured_with_usage[T: BaseModel](
        self,
        step: StepName,
        *,
        system: str,
        user: str,
        schema: type[T],
        images: Sequence[str] = (),
    ) -> StructuredResult[T]:
        self.calls.append((step, system, user, list(images)))
        add_cost("llm", self.cost_usd)
        answer = self.picks.pop(0)
        return StructuredResult(schema.model_validate(answer.model_dump()), USAGE)


@dataclass
class FailingPicker:
    kind: ErrorKind
    calls: int = 0

    def structured_with_usage[T: BaseModel](
        self,
        step: StepName,
        *,
        system: str,
        user: str,
        schema: type[T],
        images: Sequence[str] = (),
    ) -> StructuredResult[T]:
        self.calls += 1
        raise LLMCallError(step, self.kind, "failed")


def candidate(number: int) -> CardPhotoCandidate:
    return CardPhotoCandidate(
        file=commons_photo(number), photo=b"photo", small_jpeg=f"small {number}".encode()
    )


# --- which photos may be candidates ---------------------------------------------------------


@pytest.mark.parametrize(
    ("width", "height"), [(1900, 1000), (1500, 1000), (1000, 1000), (1000, 1500), (1080, 2000)]
)
def test_wide_square_and_tall_photos_fit_a_card(width: int, height: int) -> None:
    assert fits_an_editorial_card(commons_photo(1, width=width, height=height))


@pytest.mark.parametrize(("width", "height"), [(2000, 1000), (300, 1000)])
def test_panoramas_and_thin_strips_dont_fit_a_card(width: int, height: int) -> None:
    assert not fits_an_editorial_card(commons_photo(1, width=width, height=height))


def test_only_jpeg_photos_fit_a_card() -> None:
    assert not fits_an_editorial_card(commons_photo(1, mime="image/png"))


def test_a_photo_under_a_licence_the_rules_forbid_doesnt_fit_a_card() -> None:
    assert not fits_an_editorial_card(commons_photo(1, licence_name="CC BY-NC-SA 4.0"))


def test_an_old_photo_doesnt_fit_a_card() -> None:
    assert not fits_an_editorial_card(commons_photo(1, date_taken="1936-03-01"))


# --- the candidates -------------------------------------------------------------------------


def test_candidates_are_the_fitting_search_results_downloaded_and_shrunk() -> None:
    commons = FakeCommons(
        results={
            "hydroelectric dam": [
                commons_photo(1),
                commons_photo(2, licence_name="CC BY-NC 3.0"),
                commons_photo(3, width=3000, height=1000),
                commons_photo(4),
            ]
        }
    )
    found = card_photo_candidates(commons, "hydroelectric dam", shrink=fake_shrink)
    assert [c.file.title for c in found] == ["File:Dam 1.jpg", "File:Dam 4.jpg"]
    assert commons.searches == ["hydroelectric dam"]
    assert commons.downloaded == [
        "https://upload.wikimedia.org/dam-1.jpg",
        "https://upload.wikimedia.org/dam-4.jpg",
    ]
    assert found[0].photo == b"photo of https://upload.wikimedia.org/dam-1.jpg"
    assert found[0].small_jpeg == b"small photo of https://upload.wikimedia.org/dam-1.jpg"


def test_at_most_ten_candidates_are_downloaded() -> None:
    commons = FakeCommons(results={"dam": [commons_photo(n) for n in range(1, 21)]})
    found = card_photo_candidates(commons, "dam", shrink=fake_shrink)
    assert len(found) == 10
    assert len(commons.downloaded) == 10


def test_only_a_tall_photo_is_made_card_shaped() -> None:
    commons = FakeCommons(
        results={"dam": [commons_photo(1), commons_photo(2, width=1080, height=1620)]}
    )
    found = card_photo_candidates(
        commons, "dam", shrink=fake_shrink, fit_tall_photo=lambda photo: b"whole " + photo
    )
    assert [c.photo for c in found] == [
        b"photo of https://upload.wikimedia.org/dam-1.jpg",
        b"whole photo of https://upload.wikimedia.org/dam-2.jpg",
    ]
    assert found[1].small_jpeg.startswith(b"small whole ")


def test_the_shortlist_chooses_which_fitting_photos_are_downloaded() -> None:
    commons = FakeCommons(
        results={"dam": [commons_photo(1), commons_photo(2, mime="image/png"), commons_photo(3)]}
    )
    found = card_photo_candidates(
        commons, "dam", shrink=fake_shrink, shortlist=lambda files: list(reversed(files))
    )
    assert [c.file.title for c in found] == ["File:Dam 3.jpg", "File:Dam 1.jpg"]


def test_ffmpeg_shows_a_tall_photo_whole_in_a_card_shaped_picture(tmp_path: Path) -> None:
    tall = tmp_path / "tall.jpg"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:size=400x900", "-frames:v", "1",
         str(tall)],
        check=True,
    )  # fmt: skip
    fitted = fit_tall_photo_to_the_card(tall.read_bytes())
    assert fitted is not None
    shaped = tmp_path / "fitted.jpg"
    shaped.write_bytes(fitted)
    size = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0",
         str(shaped)],
        check=True, capture_output=True, text=True,
    ).stdout.strip()  # fmt: skip
    assert size == "1380,960"
    assert fit_tall_photo_to_the_card(b"not a photo") is None


def test_a_photo_that_wont_download_or_shrink_is_skipped_for_the_next() -> None:
    commons = FakeCommons(
        results={"dam": [commons_photo(1), commons_photo(2), commons_photo(3)]},
        downloads={"https://upload.wikimedia.org/dam-1.jpg": None},
    )

    def shrink_fails_on_photo_2(photo: bytes) -> bytes | None:
        return None if b"dam-2" in photo else b"small"

    found = card_photo_candidates(commons, "dam", limit=2, shrink=shrink_fails_on_photo_2)
    assert [c.file.title for c in found] == ["File:Dam 3.jpg"]


def test_photos_already_on_other_cards_are_left_out_before_downloading() -> None:
    commons = FakeCommons(results={"dam": [commons_photo(1), commons_photo(2), commons_photo(3)]})
    found = card_photo_candidates(
        commons, "dam", shrink=fake_shrink, leave_out=frozenset({"File:Dam 1.jpg"})
    )
    assert [c.file.title for c in found] == ["File:Dam 2.jpg", "File:Dam 3.jpg"]
    assert "https://upload.wikimedia.org/dam-1.jpg" not in commons.downloaded


def test_commons_not_answering_is_passed_on() -> None:
    with pytest.raises(WikimediaUnavailableError):
        card_photo_candidates(FakeCommons(unavailable=True), "dam", shrink=fake_shrink)


@dataclass
class CommonsBusyAfter(FakeCommons):
    """Searches answer; downloads answer ``good_downloads`` times, then stay at 429."""

    good_downloads: int = 0

    def download_photo(self, url: str) -> DownloadedFile | None:
        if len(self.downloaded) >= self.good_downloads:
            self.downloaded.append(url)
            raise WikimediaUnavailableError("download status 429")
        return super().download_photo(url)


def test_a_download_that_stays_busy_keeps_the_candidates_already_downloaded() -> None:
    commons = CommonsBusyAfter(
        results={"dam": [commons_photo(n) for n in range(1, 6)]}, good_downloads=2
    )
    found = card_photo_candidates(commons, "dam", shrink=fake_shrink)
    assert [c.file.title for c in found] == ["File:Dam 1.jpg", "File:Dam 2.jpg"]
    assert len(commons.downloaded) == 3  # it stops at the busy one


def test_a_download_that_stays_busy_with_none_downloaded_is_passed_on() -> None:
    commons = CommonsBusyAfter(results={"dam": [commons_photo(1)]}, good_downloads=0)
    with pytest.raises(WikimediaUnavailableError):
        card_photo_candidates(commons, "dam", shrink=fake_shrink)


def test_a_photo_is_shrunk_to_640_px_wide_with_ffmpeg(tmp_path: Path) -> None:
    big = tmp_path / "big.jpg"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=1280x800",
         "-frames:v", "1", str(big)],
        check=True,
    )  # fmt: skip
    small = shrink_to_candidate_width(big.read_bytes())
    assert small is not None and small.startswith(b"\xff\xd8")  # a JPEG
    shrunk = tmp_path / "small.jpg"
    shrunk.write_bytes(small)
    size = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height", "-of", "csv=p=0", str(shrunk)],
        check=True, capture_output=True, text=True,
    ).stdout.strip()  # fmt: skip
    assert size == "640,400"


def test_a_photo_ffmpeg_cant_read_isnt_shrunk() -> None:
    assert shrink_to_candidate_width(b"not a photo") is None


# --- the pick -------------------------------------------------------------------------------


def run_pick(
    tmp_path: Path,
    picker: FakePicker | FailingPicker,
    *,
    candidates: Sequence[CardPhotoCandidate] = (),
    limit: float = 3.0,
    named_place_or_person: str | None = None,
) -> PhotoPick:
    return pick_card_photo(
        topic="Why cats purr",
        lines=["Water falls through the turbine.", "It spins the generator."],
        photo_search="hydroelectric turbine",
        named_place_or_person=named_place_or_person,
        candidates=list(candidates) or [candidate(1), candidate(2)],
        picker=picker,
        prompt=PROMPT,
        ledger=CostLedger(tmp_path / "cost-ledger.json"),
        cost_limit_usd=limit,
    )


def test_the_picker_sees_every_candidate_in_order_with_its_commons_text(tmp_path: Path) -> None:
    picker = FakePicker([PhotoPick(pick=1, why="Clear turbine.", place_label="Dam 2")])
    picked = run_pick(tmp_path, picker, named_place_or_person="Hoover Dam")
    assert picked == PhotoPick(pick=1, why="Clear turbine.", place_label="Dam 2")
    [(step, system, user, images)] = picker.calls
    assert step == PICK_PHOTO_STEP == "video_pick_photo"
    assert system == "Pick the photo."
    assert images == [
        "data:image/jpeg;base64," + base64.b64encode(b"small 1").decode(),
        "data:image/jpeg;base64," + base64.b64encode(b"small 2").decode(),
    ]
    assert "Water falls through the turbine. It spins the generator." in user
    assert "hydroelectric turbine" in user
    assert "<must_be>\nHoover Dam\n</must_be>" in user
    assert user.index("Dam 1") < user.index("Dam number 1, seen from downstream")
    assert user.index("Dam number 1") < user.index("Dam 2")


def test_no_named_place_leaves_must_be_empty(tmp_path: Path) -> None:
    picker = FakePicker([PhotoPick(pick=0, why="Fine.", place_label="")])
    run_pick(tmp_path, picker)
    assert "<must_be>\n\n</must_be>" in picker.calls[0][2]


def test_a_pick_of_none_keeps_its_place_label_so_the_no_ai_rule_sees_it(tmp_path: Path) -> None:
    # "None fit, but they are all of Aswan": the label stops an AI image standing in for Aswan.
    picker = FakePicker(
        [PhotoPick(pick=-1, why="All are diagrams.", place_label=" Aswan  High Dam, Egypt ")]
    )
    assert run_pick(tmp_path, picker) == PhotoPick(
        pick=-1, why="All are diagrams.", place_label="Aswan High Dam, Egypt"
    )


def test_a_pick_past_the_last_candidate_counts_as_none_with_no_label(tmp_path: Path) -> None:
    picker = FakePicker([PhotoPick(pick=5, why="Made up.", place_label="Somewhere")])
    assert run_pick(tmp_path, picker) == PhotoPick(pick=-1, why="Made up.", place_label="")


def test_a_negative_pick_other_than_none_counts_as_none_with_no_label(tmp_path: Path) -> None:
    picker = FakePicker([PhotoPick(pick=-3, why="Odd.", place_label="Somewhere")])
    assert run_pick(tmp_path, picker) == PhotoPick(pick=-1, why="Odd.", place_label="")


def test_the_pick_is_not_asked_for_past_the_cost_limit(tmp_path: Path) -> None:
    picker = FakePicker([PhotoPick(pick=0, why="Fine.", place_label="")])
    with pytest.raises(CostLimitReachedError):
        run_pick(tmp_path, picker, limit=0.01)
    assert picker.calls == []


def test_the_pick_is_paid_and_recorded_as_finding_pictures(tmp_path: Path) -> None:
    run_pick(tmp_path, FakePicker([PhotoPick(pick=0, why="Fine.", place_label="")]))
    ledger = CostLedger(tmp_path / "cost-ledger.json")
    assert ledger.anthropic_usd() == pytest.approx(0.04)
    assert [entry.step for entry in ledger.entries()] == ["making_pictures"]


def test_a_pick_opus_couldnt_make_says_why_in_plain_words(tmp_path: Path) -> None:
    with pytest.raises(PhotoPickUnavailableError) as raised:
        run_pick(tmp_path, FailingPicker("truncated"))
    assert raised.value.plain_reason == "Opus's answer was cut off"


@pytest.mark.parametrize("kind", ["auth", "credits"])
def test_a_refused_key_or_no_credit_fails_the_step(tmp_path: Path, kind: ErrorKind) -> None:
    with pytest.raises(VideoStepError) as raised:
        run_pick(tmp_path, FailingPicker(kind))
    assert raised.value.step == "making_pictures"


# --- the simpler search ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("photo_search", "simpler"),
    [
        # The three searches that found nothing on the real hydro run (2026-12-09).
        ("tall concrete arch dam", "arch dam"),
        ("generator stator copper winding", "copper winding"),
        ("river below dam tailrace", "dam tailrace"),
        # Little words don't count as the last content words.
        ("the blades of the turbine", "blades turbine"),
    ],
)
def test_the_simpler_search_is_the_last_two_content_words(photo_search: str, simpler: str) -> None:
    assert simpler_photo_search(photo_search, None) == simpler


def test_the_simpler_search_keeps_the_named_place_in() -> None:
    assert simpler_photo_search("Hoover Dam intake towers at dusk", "Hoover Dam") == (
        "Hoover Dam towers dusk"
    )
    assert simpler_photo_search("spillway of Itaipu Dam in flood", "Itaipu Dam") == (
        "Itaipu Dam spillway flood"
    )


@pytest.mark.parametrize(
    ("photo_search", "simpler"),
    [
        # The searches that lost "cat" on the real cat run (2026-12-09): "close up",
        # "against leg" and "relaxing sofa" found beetles, models and couples.
        ("purring cat close up", "cat close up"),
        ("cat rubbing against leg", "cat against leg"),
        ("cat relaxing on sofa", "cat sofa"),
        ("veterinarian examining cat", "examining cat"),
        ("kittens nursing mother cat", "nursing mother cat"),
        ("cat sofa", "cat"),
    ],
)
def test_the_simpler_search_keeps_the_video_subject(photo_search: str, simpler: str) -> None:
    assert simpler_photo_search(photo_search, None, topic="Why do cats purr?") == simpler


def test_the_video_subject_matches_singular_or_plural() -> None:
    topic = "How hydro electric dams work"
    assert simpler_photo_search("tall concrete arch dam", None, topic=topic) == (
        "concrete arch dam"
    )


def test_a_search_without_the_video_subject_is_simplified_as_before() -> None:
    topic = "Why do cats purr?"
    assert simpler_photo_search("generator stator copper winding", None, topic=topic) == (
        "copper winding"
    )


def test_there_is_no_simpler_search_when_it_would_be_the_same() -> None:
    assert simpler_photo_search("turbine blades", None) is None
    assert simpler_photo_search("turbine", None) is None
    assert simpler_photo_search("Hoover Dam spillway", "Hoover Dam") is None
    assert simpler_photo_search("", None) is None


# --- the name in the line, and the topic ------------------------------------------------------


@pytest.mark.parametrize(
    ("search", "name", "must_show"),
    [
        ("Ada Byron mathematician", "Ada Lovelace", "Ada Lovelace"),
        ("old brass gears", "Ada Lovelace", None),
        ("market of spices", "Isle of Wight", None),
        ("old brass gears", None, None),
    ],
)
def test_the_photo_must_show_the_name_only_when_the_search_asks_for_it(
    search: str, name: str | None, must_show: str | None
) -> None:
    assert name_the_photo_must_show(search, name) == must_show


def test_the_pick_is_told_the_videos_topic() -> None:
    request = pick_request(
        topic="Why cats purr",
        lines=["They do it at rest."],
        photo_search="cat asleep",
        named_place_or_person=None,
        candidates=[],
    )
    assert request.startswith("<topic>\nWhy cats purr\n</topic>")
