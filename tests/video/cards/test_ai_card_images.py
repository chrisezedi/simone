"""AI images for editorial-stack photo cards with no fitting real photo: the no-AI rule, the
cinematic prompt, and the made-then-checked image (one more try on a "no", a text card on two)."""

import base64
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from pydantic import BaseModel

from simone.config import SEEDREAM_FIRST_MODEL, SEEDREAM_WORST_CASE_USD
from simone.costs import add_cost
from simone.llm.client import StructuredResult
from simone.llm.errors import LLMCallError, StepName
from simone.pipeline.prompt_store import FetchedPrompt
from simone.video.cards.ai_card_images import (
    CHECK_AI_IMAGE_PROMPT_NAME,
    CHECK_AI_IMAGE_STEP,
    AcceptedAiImage,
    AiImageCheck,
    AiImageUnavailable,
    RejectedAiImages,
    card_image_prompt,
    make_checked_ai_image,
    why_no_ai_image,
)
from simone.video.openrouter_media_client import GeneratedPicture, MediaCallError
from simone.video.video_cost_ledger import CostLedger, CostLimitReachedError
from simone.video.video_steps import VideoStepError
from tests.video.cards.test_card_plan import make_card
from tests.video.cards.test_card_planning import USAGE

IMAGE_COST_USD = 0.03
CHECK_COST_USD = 0.02
LINE = "Inside, loops of copper wire sit around the spinning magnets."


# --- the no-AI rule -------------------------------------------------------------------------


def test_a_generic_subject_may_be_an_ai_image() -> None:
    card = make_card("copper", [1], photo_search="copper coil", headline="Copper coil")
    assert why_no_ai_image(card, picker_place_label="", lines=[LINE]) is None


def test_a_named_place_or_person_may_not_be_an_ai_image() -> None:
    card = make_card("hoover", [1], named_place_or_person="Hoover Dam")
    assert why_no_ai_image(card, picker_place_label="", lines=[]) == (
        "an AI image may not stand in for Hoover Dam"
    )


def test_a_border_or_map_may_not_be_an_ai_image() -> None:
    card = make_card("border", [1], shows_border_or_map=True)
    assert (
        why_no_ai_image(card, picker_place_label="", lines=[])
        == "an AI image would invent the borders"
    )


def test_a_place_the_picker_named_may_not_be_an_ai_image() -> None:
    assert why_no_ai_image(
        make_card("dam", [1]), picker_place_label=" Itaipu Dam, Brazil ", lines=[]
    ) == ("an AI image may not stand in for Itaipu Dam, Brazil")


# A capitalised word that doesn't start a sentence is likely a name: a person, place or brand.
# The plan may forget to set named_place_or_person, so the capital letter is a backstop.


@pytest.mark.parametrize(
    ("photo_search", "headline", "line"),
    [
        # Realistic misses from the hydro and dam runs: the country or place is only in the
        # search words, the question, or mid-line.
        ("dam spillway Nigeria", "The spillway", "Water pours over the spillway."),
        ("concrete arch dam", "Why Aswan?", "Engineers chose the river."),
        ("concrete arch dam", "The dam", "Engineers in Egypt chose the river."),
        ("concrete arch dam", "The dam", "It holds back the Nile. The dam is huge."),
        ("hydroelectric turbine", "Francis turbine", "Water spins a Francis turbine."),
        ("hydroelectric turbine", "The turbine", "Most dams use a Francis turbine."),
        ("hydroelectric turbine", "The turbine", "Water spins it! Then Siemens wins."),
        # A search is a few words, not a sentence: a capital anywhere in it counts.
        ("Aswan dam", "The dam", "The river was tamed."),
    ],
)
def test_a_likely_name_may_not_be_an_ai_image(photo_search: str, headline: str, line: str) -> None:
    card = make_card("card", [1], photo_search=photo_search, headline=headline)
    why_not = why_no_ai_image(card, picker_place_label="", lines=[line])
    assert why_not is not None and "may name a real" in why_not


@pytest.mark.parametrize(
    ("photo_search", "headline", "lines"),
    [
        ("copper coil", "Copper coil", ["Inside, loops of copper wire sit around the magnets."]),
        ("steep penstock pipe", "Steep pipe", ["Water rushes down. It hits the blades!"]),
        ("generator stator", "The stator", ["I think it's clever.", "Then the coil spins."]),
        ("turbine blades", "Why so big?", ['"Bigger blades," engineers say, "catch more."']),
    ],
)
def test_ordinary_capitals_still_allow_an_ai_image(
    photo_search: str, headline: str, lines: list[str]
) -> None:
    card = make_card("card", [1], photo_search=photo_search, headline=headline)
    assert why_no_ai_image(card, picker_place_label="", lines=lines) is None


def test_a_card_the_plan_repair_turned_into_a_photo_card_may_not_be_an_ai_image() -> None:
    # "So why build more dams?" was a text card; the repair rebuilt its headline from content
    # words and copied it into the search. There is no capital left, but the search was never
    # chosen as a picture, so no AI image is made of it.
    card = make_card(
        "why", [1], kind="photo", photo_search="build more dams", headline="build more dams"
    )
    assert why_no_ai_image(card, picker_place_label="", lines=["So why build more dams?"]) == (
        "the plan repair made this card's search from its headline"
    )


def test_the_note_names_the_likely_name() -> None:
    card = make_card("card", [1], photo_search="dam spillway Nigeria", headline="Spillway")
    assert why_no_ai_image(card, picker_place_label="", lines=["It overflows."]) == (
        '"Nigeria" may name a real place, person or brand an AI image may not stand in for'
    )


def test_a_search_with_nothing_generic_left_to_show_may_not_be_an_ai_image() -> None:
    card = make_card("card", [1], photo_search="of the", headline="The")
    assert why_no_ai_image(card, picker_place_label="", lines=["It is the one."]) is not None


# --- the prompt -----------------------------------------------------------------------------


def test_the_prompt_asks_for_a_realistic_cinematic_photo_of_the_subject() -> None:
    prompt = card_image_prompt("generator stator copper winding", [LINE])
    assert prompt.startswith("Realistic cinematic photograph of generator stator copper winding")
    assert "copper wire" in prompt  # the line's words, so the picture fits what is said
    for rule in ("natural light", "no text", "no people's faces", "no maps", "no logos"):
        assert rule in prompt.lower()
    assert "vertical" not in prompt.lower()  # the card is wide
    assert "a generic example, not any specific real place, landmark, brand or person" in prompt


def test_the_prompt_never_carries_a_capitalised_word() -> None:
    # "Nigeria" starts its sentence, so the backstop let the card through: the prompt must
    # still never say it.
    prompt = card_image_prompt(
        "dam spillway", ["Nigeria needs more power.", "So the Kainji spillway overflows."]
    )
    assert "Nigeria" not in prompt and "Kainji" not in prompt and "So " not in prompt
    assert "spillway" in prompt and "power" in prompt


# --- making and checking --------------------------------------------------------------------


@dataclass
class FakeImageMaker:
    """Makes numbered pictures in turn (a ``MediaCallError`` in the list is raised instead)."""

    failures: list[MediaCallError | None] = field(default_factory=list)
    prompts: list[str] = field(default_factory=list)
    models: list[str] = field(default_factory=list)

    def make_card_image(self, prompt: str, *, model: str) -> GeneratedPicture:
        self.prompts.append(prompt)
        self.models.append(model)
        add_cost("llm", IMAGE_COST_USD)
        failure = self.failures.pop(0) if self.failures else None
        if failure is not None:
            raise failure
        return GeneratedPicture(
            data=f"png {len(self.prompts)}".encode(), mime_type="image/png", cost_usd=None
        )


@dataclass
class FakeChecker:
    """Answers each check in turn (an ``LLMCallError`` is raised instead of an answer)."""

    answers: list[BaseModel | LLMCallError] = field(default_factory=list)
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
        add_cost("llm", CHECK_COST_USD)
        answer = self.answers.pop(0)
        if isinstance(answer, LLMCallError):
            raise answer
        return StructuredResult(schema.model_validate(answer.model_dump()), USAGE)


def passes(yes: bool = True) -> AiImageCheck:
    return AiImageCheck(fit_to_show=yes, why="Copper coils, sharp, no text.")


def fake_shrink(picture: bytes) -> bytes | None:
    return b"small " + picture


@dataclass
class Making:
    tmp_path: Path
    maker: FakeImageMaker = field(default_factory=FakeImageMaker)
    checker: FakeChecker = field(default_factory=FakeChecker)
    cost_limit_usd: float = 3.0
    fetched: list[str] = field(default_factory=list)
    progress_lines: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.ledger = CostLedger(self.tmp_path / "cost-ledger.json")

    def fetch(self, name: str) -> FetchedPrompt:
        self.fetched.append(name)
        return FetchedPrompt(name=name, version=1, text="Check the AI image.")

    def picture_made(self, line: str) -> None:
        self.progress_lines.append(line)

    def run(self) -> AcceptedAiImage | RejectedAiImages | AiImageUnavailable:
        return make_checked_ai_image(
            lines=[LINE],
            photo_search="generator stator copper winding",
            maker=self.maker,
            checker=self.checker,
            shrink=fake_shrink,
            fetch_prompt=self.fetch,
            ledger=self.ledger,
            cost_limit_usd=self.cost_limit_usd,
            progress=self,
        )


@pytest.fixture
def making(tmp_path: Path) -> Making:
    return Making(tmp_path=tmp_path)


def test_an_image_that_passes_its_check_is_accepted(making: Making) -> None:
    making.checker.answers = [passes()]
    assert making.run() == AcceptedAiImage(picture=b"png 1")
    assert making.maker.models == [SEEDREAM_FIRST_MODEL]
    assert making.maker.prompts == [card_image_prompt("generator stator copper winding", [LINE])]
    assert making.checker.steps == [CHECK_AI_IMAGE_STEP]
    assert making.fetched == [CHECK_AI_IMAGE_PROMPT_NAME]
    assert making.progress_lines == ["Made an AI image of generator stator copper winding"]


def test_the_check_sees_the_shrunk_image_the_line_and_the_subject(making: Making) -> None:
    making.checker.answers = [passes()]
    making.run()
    request = making.checker.requests[0]
    assert f"<line>\n{LINE}\n</line>" in request
    assert "<card_should_show>\ngenerator stator copper winding\n</card_should_show>" in request
    [image] = making.checker.images[0]
    assert image.startswith("data:image/jpeg;base64,")
    assert base64.b64decode(image.split(",", 1)[1]) == b"small png 1"


def test_a_rejected_image_is_made_once_more(making: Making) -> None:
    making.checker.answers = [passes(False), passes()]
    assert making.run() == AcceptedAiImage(picture=b"png 2")
    assert len(making.maker.prompts) == 2 and len(making.checker.steps) == 2


def test_two_rejected_images_mean_a_text_card(making: Making) -> None:
    making.checker.answers = [passes(False), passes(False)]
    outcome = making.run()
    assert outcome == RejectedAiImages(why="Copper coils, sharp, no text.")
    assert len(making.maker.prompts) == 2


def test_both_images_and_checks_go_on_the_ledger(making: Making) -> None:
    making.checker.answers = [passes(False), passes()]
    making.run()
    assert making.ledger.openrouter_usd() == pytest.approx(2 * IMAGE_COST_USD)
    assert making.ledger.anthropic_usd() == pytest.approx(2 * CHECK_COST_USD)


def test_the_cost_limit_is_checked_before_each_image(making: Making) -> None:
    making.cost_limit_usd = SEEDREAM_WORST_CASE_USD / 2
    with pytest.raises(CostLimitReachedError):
        making.run()
    assert making.maker.prompts == []


def test_an_image_that_couldnt_be_made_is_unavailable(making: Making) -> None:
    making.maker.failures = [MediaCallError("timeout", "request timed out", None)]
    outcome = making.run()
    assert isinstance(outcome, AiImageUnavailable)
    assert making.checker.steps == []


def test_a_refused_key_stops_the_step(making: Making) -> None:
    making.maker.failures = [MediaCallError("credits", "status 402", 402)]
    with pytest.raises(VideoStepError):
        making.run()


def test_a_check_opus_couldnt_make_is_unavailable(making: Making) -> None:
    making.checker.answers = [LLMCallError("video_check_ai_image", "timeout", "slow")]
    outcome = making.run()
    assert isinstance(outcome, AiImageUnavailable)
    assert outcome.plain_reason != ""


def test_an_image_ffmpeg_cant_read_is_unavailable(making: Making) -> None:
    outcome = make_checked_ai_image(
        lines=[LINE],
        photo_search="copper",
        maker=making.maker,
        checker=making.checker,
        shrink=lambda picture: None,
        fetch_prompt=making.fetch,
        ledger=making.ledger,
        cost_limit_usd=3.0,
        progress=making,
    )
    assert isinstance(outcome, AiImageUnavailable)
    assert making.checker.steps == []


def test_a_check_prompt_that_cant_be_fetched_stops_before_any_image_is_paid_for(
    making: Making,
) -> None:
    def no_prompt(name: str) -> FetchedPrompt:
        raise VideoStepError("making_pictures", f"Couldn't fetch the {name} prompt")

    with pytest.raises(VideoStepError):
        make_checked_ai_image(
            lines=[LINE],
            photo_search="copper",
            maker=making.maker,
            checker=making.checker,
            shrink=fake_shrink,
            fetch_prompt=no_prompt,
            ledger=making.ledger,
            cost_limit_usd=3.0,
            progress=making,
        )
    assert making.maker.prompts == []
