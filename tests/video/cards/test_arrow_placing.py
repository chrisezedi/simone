"""Arrow placing for editorial-stack photo cards: the card-view crop matches the page's cover
crop, a tip by the edge is rejected before paying for the check, a "no" from either call means
no arrow, a saved arrow is reused, and the cost limit is checked before each call."""

import base64
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from pydantic import BaseModel

from agents.video.cards.arrow_placing import (
    CHECK_ARROW_STEP,
    PLACE_ARROW_STEP,
    ArrowCheckAnswer,
    ArrowPlacingTools,
    ArrowTipAnswer,
    CardArrow,
    CoverCrop,
    card_view_crop,
    check_crop_box,
    crop_to_card_view,
    is_too_near_an_edge,
    mark_the_tip,
    place_card_arrows,
)
from agents.video.cards.card_pictures import CardPicture
from agents.video.cards.card_plan import CardPlan
from agents.video.video_cost_ledger import (
    IMAGE_AS_CHARACTERS,
    CostLedger,
    CostLimitReachedError,
    worst_case_call_cost_usd,
)
from agents.video.video_steps import VideoStepError, VideoStoppedError
from core.config import VIDEO_OPUS_PRICE
from core.costs import add_cost
from core.llm.client import MAX_TOKENS, StructuredResult
from core.llm.errors import LLMCallError, StepName
from core.prompt_store import FetchedPrompt
from tests.video.cards.test_card_page import HYDRO_LINES, hydro_plan, make_script
from tests.video.cards.test_card_planning import USAGE

SCRIPT = make_script(HYDRO_LINES)
CALL_COST_USD = 0.02


def ffprobe_size(path: Path) -> tuple[int, int]:
    shown = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height", "-of", "csv=p=0", str(path)],
        check=True, capture_output=True, text=True,
    ).stdout.strip()  # fmt: skip
    width, height = shown.split(",")[:2]
    return int(width), int(height)


def make_photo(path: Path, width: int, height: int) -> Path:
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size={width}x{height}",
         "-frames:v", "1", str(path)],
        check=True,
    )  # fmt: skip
    return path


# --- the geometry ----------------------------------------------------------------------------


def test_a_wide_photo_loses_its_sides() -> None:
    # 1600x800 (2.0 wide) scaled to 640 tall is 1280 wide: 180 px go from each side.
    assert card_view_crop(1600, 800) == CoverCrop(
        scaled_width=1280, scaled_height=640, left=180, top=0
    )


def test_a_tall_photo_loses_its_top_and_bottom() -> None:
    # 1000x1000 scaled to 920 wide is 920 tall: 140 px go from the top and the bottom.
    assert card_view_crop(1000, 1000) == CoverCrop(
        scaled_width=920, scaled_height=920, left=0, top=140
    )


def test_a_photo_shaped_like_the_card_is_only_scaled() -> None:
    assert card_view_crop(1840, 1280) == CoverCrop(
        scaled_width=920, scaled_height=640, left=0, top=0
    )
    assert card_view_crop(460, 320) == CoverCrop(scaled_width=920, scaled_height=640, left=0, top=0)


def test_the_card_view_is_cut_920_by_640_with_ffmpeg(tmp_path: Path) -> None:
    for width, height in ((1280, 960), (1600, 800), (920, 640)):
        photo = make_photo(tmp_path / f"photo-{width}.jpg", width, height)
        card_view = crop_to_card_view(photo)
        assert card_view is not None and card_view.startswith(b"\xff\xd8")
        out = tmp_path / f"view-{width}.jpg"
        out.write_bytes(card_view)
        assert ffprobe_size(out) == (920, 640)


def test_a_photo_ffmpeg_cant_read_has_no_card_view(tmp_path: Path) -> None:
    broken = tmp_path / "broken.jpg"
    broken.write_bytes(b"not a photo")
    assert crop_to_card_view(broken) is None


@pytest.mark.parametrize(
    ("tip", "too_near"),
    [
        ((460, 320), False),
        ((40, 40), False),
        ((880, 600), False),
        ((39, 320), True),
        ((881, 320), True),
        ((460, 39), True),
        ((460, 601), True),
        ((-5, 320), True),
        ((460, 2000), True),
    ],
)
def test_a_tip_within_40_px_of_an_edge_is_too_near(tip: tuple[int, int], too_near: bool) -> None:
    assert is_too_near_an_edge(*tip) is too_near


def test_the_checking_crop_is_centred_on_the_tip_and_kept_inside_the_card() -> None:
    middle = check_crop_box(460, 320)
    assert (middle.left, middle.top, middle.tip_x_inside, middle.tip_y_inside) == (
        310,
        170,
        150,
        150,
    )
    corner = check_crop_box(50, 600)
    assert (corner.left, corner.top) == (0, 340)
    assert (corner.tip_x_inside, corner.tip_y_inside) == (50, 260)


def test_the_marked_tip_is_a_600_px_square(tmp_path: Path) -> None:
    card_view = crop_to_card_view(make_photo(tmp_path / "photo.jpg", 1280, 960))
    assert card_view is not None
    marked = mark_the_tip(card_view, 860, 60)
    assert marked is not None
    out = tmp_path / "marked.jpg"
    out.write_bytes(marked)
    assert ffprobe_size(out) == (600, 600)


# --- placing ---------------------------------------------------------------------------------


@dataclass
class FakeArrowLlm:
    """Answers each place and check call in turn (an ``LLMCallError`` is raised in place of an
    answer), costing ``CALL_COST_USD`` each; remembers the steps and requests."""

    tips: list[ArrowTipAnswer | LLMCallError] = field(default_factory=list)
    checks: list[ArrowCheckAnswer | LLMCallError] = field(default_factory=list)
    steps: list[StepName] = field(default_factory=list)
    requests: list[str] = field(default_factory=list)
    images: list[list[str]] = field(default_factory=list)

    def structured_with_usage[T: BaseModel](
        self,
        step: StepName,
        *,
        system: str,
        user: str,
        schema: type[T],
        images: Sequence[str] = (),
    ) -> StructuredResult[T]:
        self.steps.append(step)
        self.requests.append(user)
        self.images.append(list(images))
        add_cost("llm", CALL_COST_USD)
        answers: list[ArrowTipAnswer | LLMCallError] | list[ArrowCheckAnswer | LLMCallError] = (
            self.tips if step == PLACE_ARROW_STEP else self.checks
        )
        answer = answers.pop(0)
        if isinstance(answer, LLMCallError):
            raise answer
        return StructuredResult(schema.model_validate(answer.model_dump()), USAGE)


def worst_case_arrow_call_usd() -> float:
    return worst_case_call_cost_usd(
        prompt_characters=len("The video/place_arrow prompt.")
        + len(f"<line>\n{HYDRO_LINES[5]}\n</line>\n\n<part>\nblades\n</part>\n\n")
        + len("<image_size>\n920 x 640 pixels\n</image_size>")
        + IMAGE_AS_CHARACTERS,
        max_tokens=MAX_TOKENS[PLACE_ARROW_STEP],
        price=VIDEO_OPUS_PRICE,
    )


def tip_at(x: int, y: int) -> ArrowTipAnswer:
    return ArrowTipAnswer(part_is_visible=True, x=x, y=y, why="The blades are there.")


def on_it(yes: bool = True) -> ArrowCheckAnswer:
    return ArrowCheckAnswer(square_is_on_the_part=yes, why="The square is on a blade.")


@dataclass
class RecordedProgress:
    lines: list[str] = field(default_factory=list)

    def picture_made(self, line: str) -> None:
        self.lines.append(line)


def fake_crop(photo: Path) -> bytes | None:
    return b"VIEW " + photo.read_bytes()


def fake_mark(card_view: bytes, tip_x: int, tip_y: int) -> bytes | None:
    return card_view + f" MARK {tip_x},{tip_y}".encode()


def arrow_plan() -> CardPlan:
    """The hydro plan with an arrow on the blades card (frame 6)."""
    return hydro_plan(blades={"arrow_part": "blades", "arrow_draw_word": "blades"})


def photo_pictures(*card_ids: str) -> list[CardPicture]:
    return [
        CardPicture(
            card_id=card_id,
            file=f"{card_id}.jpg",
            credit_line="Photo: x · CC BY 4.0",
            place_label="",
            note=None,
            credit=None,
        )
        for card_id in card_ids
    ]


@dataclass
class Placing:
    tmp_path: Path
    llm: FakeArrowLlm = field(default_factory=FakeArrowLlm)
    progress: RecordedProgress = field(default_factory=RecordedProgress)
    cost_limit_usd: float = 3.0
    fetched: list[str] = field(default_factory=list)
    prompt_version: int = 1
    prompt_wording: str = "The"

    def __post_init__(self) -> None:
        self.pictures_dir.mkdir(parents=True, exist_ok=True)
        for card_id in ("dam", "lake", "pipe", "blades"):
            (self.pictures_dir / f"{card_id}.jpg").write_bytes(f"photo {card_id}".encode())
        self.ledger = CostLedger(self.tmp_path / "cost-ledger.json")

    @property
    def pictures_dir(self) -> Path:
        return self.tmp_path / "pictures"

    @property
    def arrows_dir(self) -> Path:
        return self.tmp_path / "arrows"

    def fetch(self, name: str) -> FetchedPrompt:
        self.fetched.append(name)
        text = f"{self.prompt_wording} {name} prompt."
        return FetchedPrompt(name=name, version=self.prompt_version, text=text)

    def run(
        self, plan: CardPlan | None = None, pictures: list[CardPicture] | None = None
    ) -> list[CardArrow]:
        return place_card_arrows(
            plan or arrow_plan(),
            SCRIPT,
            pictures if pictures is not None else photo_pictures("dam", "lake", "pipe", "blades"),
            tools=ArrowPlacingTools(
                llm=self.llm, crop_to_card_view=fake_crop, mark_the_tip=fake_mark
            ),
            pictures_dir=self.pictures_dir,
            arrows_dir=self.arrows_dir,
            fetch_prompt=self.fetch,
            ledger=self.ledger,
            cost_limit_usd=self.cost_limit_usd,
            progress=self.progress,
        )


@pytest.fixture
def placing(tmp_path: Path) -> Placing:
    return Placing(tmp_path=tmp_path)


def test_an_agreed_tip_becomes_the_cards_arrow(placing: Placing) -> None:
    placing.llm.tips = [tip_at(700, 380)]
    placing.llm.checks = [on_it()]
    arrows = placing.run()
    assert [(arrow.card_id, arrow.part, arrow.tip_x, arrow.tip_y) for arrow in arrows] == [
        ("blades", "blades", 700, 380)
    ]
    assert placing.llm.steps == [PLACE_ARROW_STEP, CHECK_ARROW_STEP]
    assert placing.progress.lines == ["An arrow points at the blades"]


def test_the_place_call_sees_the_card_view_the_line_and_the_size(placing: Placing) -> None:
    placing.llm.tips = [tip_at(700, 380)]
    placing.llm.checks = [on_it()]
    placing.run()
    place_request, check_request = placing.llm.requests
    assert HYDRO_LINES[5] in place_request
    assert "<part>\nblades\n</part>" in place_request
    assert "920 x 640 pixels" in place_request
    assert "<part>\nblades\n</part>" in check_request

    place_image = base64.b64decode(placing.llm.images[0][0].split(",", 1)[1])
    check_image = base64.b64decode(placing.llm.images[1][0].split(",", 1)[1])
    assert place_image == b"VIEW photo blades"
    assert check_image == b"VIEW photo blades MARK 700,380"


def test_a_part_that_isnt_visible_has_no_arrow_and_no_check(placing: Placing) -> None:
    placing.llm.tips = [ArrowTipAnswer(part_is_visible=False, x=0, y=0, why="No blades shown.")]
    [arrow] = placing.run()
    assert arrow.tip_x is None and arrow.why == "No blades shown."
    assert placing.llm.steps == [PLACE_ARROW_STEP]
    assert placing.progress.lines == ["No arrow on the blades"]


def test_a_tip_by_the_edge_has_no_arrow_and_isnt_checked(placing: Placing) -> None:
    placing.llm.tips = [tip_at(900, 300)]
    [arrow] = placing.run()
    assert arrow.tip_x is None and "too near the edge" in arrow.why
    assert placing.llm.steps == [PLACE_ARROW_STEP]


def test_a_no_from_the_check_means_no_arrow(placing: Placing) -> None:
    placing.llm.tips = [tip_at(700, 380)]
    placing.llm.checks = [on_it(False)]
    [arrow] = placing.run()
    assert arrow.tip_x is None and arrow.tip_y is None
    assert arrow.why.startswith("the check said no")


def test_cards_without_a_part_or_a_photo_get_no_calls(placing: Placing) -> None:
    plan = hydro_plan(pipe={"arrow_part": "pipe"}, blades={"arrow_part": "blades"})
    assert placing.run(plan, pictures=photo_pictures("dam", "lake")) == []
    assert placing.llm.steps == []
    assert placing.fetched == []  # no prompt is fetched when no card needs one


def test_a_saved_arrow_is_reused_without_paying_again(placing: Placing) -> None:
    placing.llm.tips = [tip_at(700, 380)]
    placing.llm.checks = [on_it()]
    first = placing.run()
    assert (placing.arrows_dir / "blades.json").is_file()
    placing.llm.steps.clear()
    assert placing.run() == first
    assert placing.llm.steps == []


def test_a_saved_no_is_reused_too(placing: Placing) -> None:
    placing.llm.tips = [ArrowTipAnswer(part_is_visible=False, x=0, y=0, why="Not shown.")]
    placing.run()
    placing.llm.steps.clear()
    [arrow] = placing.run()
    assert arrow.tip_x is None and placing.llm.steps == []


def test_a_new_photo_or_part_places_the_arrow_again(placing: Placing) -> None:
    placing.llm.tips = [tip_at(700, 380), tip_at(600, 300), tip_at(500, 200)]
    placing.llm.checks = [on_it(), on_it(), on_it()]
    placing.run()
    (placing.pictures_dir / "blades.jpg").write_bytes(b"a different photo")
    [new_photo] = placing.run()
    assert (new_photo.tip_x, new_photo.tip_y) == (600, 300)
    plan = hydro_plan(blades={"arrow_part": "wheel", "arrow_draw_word": "wheel"})
    [new_part] = placing.run(plan)
    assert (new_part.part, new_part.tip_x) == ("wheel", 500)


def test_a_prompt_with_a_new_number_but_the_same_text_keeps_the_saved_arrow(
    placing: Placing,
) -> None:
    placing.llm.tips = [tip_at(700, 380)]
    placing.llm.checks = [on_it()]
    first = placing.run()
    placing.llm.steps.clear()
    placing.prompt_version = 9
    assert placing.run() == first
    assert placing.llm.steps == []


def test_an_edited_prompt_places_the_arrow_again(placing: Placing) -> None:
    placing.llm.tips = [tip_at(700, 380), tip_at(600, 300)]
    placing.llm.checks = [on_it(), on_it()]
    placing.run()
    placing.prompt_wording = "An edited"
    [arrow] = placing.run()
    assert (arrow.tip_x, arrow.tip_y) == (600, 300)


def test_each_call_is_checked_against_the_cost_limit_first(placing: Placing) -> None:
    placing.cost_limit_usd = 0.001
    with pytest.raises(CostLimitReachedError):
        placing.run()
    assert placing.llm.steps == []


def test_the_check_is_not_made_when_only_the_place_call_fits(placing: Placing) -> None:
    placing.llm.tips = [tip_at(700, 380)]
    placing.llm.checks = [on_it()]
    placing.run()
    spent = placing.ledger.total_usd()
    placing.arrows_dir.joinpath("blades.json").unlink()
    placing.llm.steps.clear()
    placing.llm.tips = [tip_at(700, 380)]
    # Room for the place call at its worst case, but not for the check after it was paid.
    placing.cost_limit_usd = spent + worst_case_arrow_call_usd() + CALL_COST_USD / 2
    with pytest.raises(CostLimitReachedError):
        placing.run()
    assert placing.llm.steps == [PLACE_ARROW_STEP]


def test_spend_goes_on_the_ledger_under_finding_pictures(placing: Placing) -> None:
    placing.llm.tips = [tip_at(700, 380)]
    placing.llm.checks = [on_it()]
    placing.run()
    assert {entry.step for entry in placing.ledger.entries()} == {"making_pictures"}
    assert placing.ledger.total_usd() == pytest.approx(2 * CALL_COST_USD)


def test_out_of_credit_fails_the_step(placing: Placing) -> None:
    placing.llm.tips = [LLMCallError(PLACE_ARROW_STEP, "credits", "out of credit", 402)]
    with pytest.raises(VideoStepError) as raised:
        placing.run()
    assert raised.value.step == "making_pictures"


def test_a_passing_failure_has_no_arrow_and_is_asked_again_next_time(placing: Placing) -> None:
    placing.llm.tips = [LLMCallError(PLACE_ARROW_STEP, "timeout", "slow", None)]
    [arrow] = placing.run()
    assert arrow.tip_x is None
    assert not (placing.arrows_dir / "blades.json").exists()
    placing.llm.tips = [tip_at(700, 380)]
    placing.llm.checks = [on_it()]
    [again] = placing.run()
    assert again.tip_x == 700


def test_a_photo_that_cant_be_cropped_has_no_arrow(placing: Placing) -> None:
    def cant_crop(photo: Path) -> bytes | None:
        return None

    [arrow] = place_card_arrows(
        arrow_plan(),
        SCRIPT,
        photo_pictures("blades"),
        tools=ArrowPlacingTools(
            llm=placing.llm, crop_to_card_view=cant_crop, mark_the_tip=fake_mark
        ),
        pictures_dir=placing.pictures_dir,
        arrows_dir=placing.arrows_dir,
        fetch_prompt=placing.fetch,
        ledger=placing.ledger,
        cost_limit_usd=3.0,
        progress=placing.progress,
    )
    assert arrow.tip_x is None and placing.llm.steps == []


def test_stop_is_checked_before_each_card(placing: Placing) -> None:
    with pytest.raises(VideoStoppedError):
        place_card_arrows(
            arrow_plan(),
            SCRIPT,
            photo_pictures("blades"),
            tools=ArrowPlacingTools(
                llm=placing.llm, crop_to_card_view=fake_crop, mark_the_tip=fake_mark
            ),
            pictures_dir=placing.pictures_dir,
            arrows_dir=placing.arrows_dir,
            fetch_prompt=placing.fetch,
            ledger=placing.ledger,
            cost_limit_usd=3.0,
            progress=placing.progress,
            should_stop=lambda: True,
        )


def test_a_stand_in_photo_never_gets_an_arrow(placing: Placing) -> None:
    pictures = [
        picture.model_copy(update={"stand_in": picture.card_id == "blades"})
        for picture in photo_pictures("dam", "lake", "pipe", "blades")
    ]
    assert placing.run(pictures=pictures) == []
    assert placing.llm.steps == []


def test_an_ai_image_never_gets_an_arrow(placing: Placing) -> None:
    pictures = photo_pictures("dam", "lake", "pipe")
    pictures.append(
        CardPicture(
            card_id="blades",
            file="blades.png",
            credit_line="AI image",
            place_label="",
            note=None,
            credit=None,
            ai_model="bytedance-seed/seedream-5-5",
        )
    )
    (placing.pictures_dir / "blades.png").write_bytes(b"ai blades")
    assert placing.run(pictures=pictures) == []
    assert placing.llm.steps == [] and placing.fetched == []
