"""Finding pictures for an editorial-stack video: each photo card's Commons search and pick, the
text-card fallbacks and their notes, the credit line, and the per-card records a resume reuses."""

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from pydantic import BaseModel

from agents.video.cards.ai_card_clips import CHECK_AI_CLIP_STEP
from agents.video.cards.ai_card_images import CHECK_AI_IMAGE_STEP, AiImageCheck
from agents.video.cards.card_pictures import (
    SECONDS_BEFORE_THE_CARDS_SET_ASIDE,
    CardPicture,
    CardPictureTools,
    SavedCardPicture,
    card_credit_line,
    find_card_pictures,
)
from agents.video.cards.card_plan import CardPlan
from agents.video.cards.diagram_page import DiagramDrawing
from agents.video.cards.photo_picking import PhotoPick
from agents.video.cards.photo_shortlist import SHORTLIST_PHOTOS_STEP
from agents.video.cards.real_card_clips import PICK_REAL_CLIP_STEP, RealClipPick
from agents.video.named_thing_photos import CommonsCandidate, commons_photo_credit
from agents.video.openrouter_media_client import MediaCallError
from agents.video.video_cost_ledger import CostLedger, CostLimitReachedError
from agents.video.video_steps import VideoStepError, VideoStoppedError
from agents.video.wikimedia_client import GENERIC_PHOTO_RESULTS, CommonsFile
from core.costs import add_cost
from core.llm.client import StructuredResult
from core.llm.errors import StepName
from core.prompt_store import FetchedPrompt
from tests.video.cards.test_ai_card_clips import FakeClipMaker, fake_frames
from tests.video.cards.test_ai_card_images import FakeChecker, FakeImageMaker
from tests.video.cards.test_card_plan import HYDRO_LINES, make_card, make_script
from tests.video.cards.test_diagram_drawing import drawing
from tests.video.cards.test_photo_picking import (
    USAGE,
    FailingPicker,
    FakeCommons,
    FakePicker,
    commons_photo,
    fake_shrink,
)
from tests.video.cards.test_real_card_clips import FakeSource, StillTaker, real_clip

PROMPT = FetchedPrompt(name="video/pick_photo", version=1, text="Pick the photo.")
SCRIPT = make_script(HYDRO_LINES)


@dataclass
class Progress:
    lines: list[str] = field(default_factory=list)

    def picture_made(self, line: str) -> None:
        self.lines.append(line)


def hydro_plan(**pipe_changes: object) -> CardPlan:
    """Two photo cards (station, pipe) around a text card and a number card."""
    return CardPlan(
        title="HYDRO DAMS",
        parts=[[1, 2], [3, 4], [5, 6]],
        cards=[
            make_card("station", [1], headline="Power station", photo_search="dam power station"),
            make_card("hoover", [2], kind="number", headline="Hoover Dam", number="4 billion"),
            make_card("why", [3, 4, 5], kind="text", headline="Why build more?"),
            make_card(
                "pipe",
                [6],
                **{"headline": "Steep pipe", "photo_search": "dam penstock pipe", **pipe_changes},
            ),
        ],
    )


def stocked_commons() -> FakeCommons:
    return FakeCommons(
        results={
            "dam power station": [commons_photo(1), commons_photo(2)],
            "dam penstock pipe": [commons_photo(3)],
        }
    )


@dataclass
class PickerAndChecker:
    """The one LLM client: photo picks go to ``picker``, AI image checks to ``checker``."""

    picker: FakePicker | FailingPicker
    checker: FakeChecker = field(default_factory=FakeChecker)
    drawings: list[DiagramDrawing] = field(default_factory=list)

    def structured_with_usage[T: BaseModel](
        self,
        step: StepName,
        *,
        system: str,
        user: str,
        schema: type[T],
        images: Sequence[str] = (),
    ) -> StructuredResult[T]:
        if step == "video_draw_diagram":
            return StructuredResult(schema.model_validate(self.drawings.pop(0).model_dump()), USAGE)
        answerer: FakePicker | FailingPicker | FakeChecker = (
            self.checker
            if step in (CHECK_AI_IMAGE_STEP, CHECK_AI_CLIP_STEP, PICK_REAL_CLIP_STEP)
            else self.picker
        )
        return answerer.structured_with_usage(
            step, system=system, user=user, schema=schema, images=images
        )


def fetch_check_prompt(name: str) -> FetchedPrompt:
    return FetchedPrompt(name=name, version=1, text="Check the AI image.")


@dataclass
class DiagramRenderer:
    def render(self, project_dir: Path, output_path: Path, should_stop: object) -> None:
        output_path.write_bytes(b"mp4")


def run(
    tmp_path: Path,
    commons: FakeCommons,
    picker: FakePicker | FailingPicker,
    *,
    plan: CardPlan | None = None,
    limit: float = 3.0,
    should_stop: Callable[[], bool] = lambda: False,
    progress: Progress | None = None,
    image_maker: FakeImageMaker | None = None,
    checker: FakeChecker | None = None,
    topic: str = "",
    clip_maker: FakeClipMaker | None = None,
    drawings: list[DiagramDrawing] | None = None,
    card_seconds: dict[str, float] | None = None,
    real_clips: FakeSource | None = None,
    sleep: Callable[[float], None] = lambda seconds: None,
) -> list[CardPicture]:
    return find_card_pictures(
        plan or hydro_plan(),
        SCRIPT,
        tools=CardPictureTools(
            commons=commons,
            picker=PickerAndChecker(picker, checker or FakeChecker(), drawings or []),
            image_maker=image_maker or FakeImageMaker(),
            shrink=fake_shrink,
            clip_maker=clip_maker,
            real_clip_sources=[real_clips] if real_clips else [],
            still_at=StillTaker(),
            take_frames=fake_frames,
            sleep=sleep,
            diagram_renderer=DiagramRenderer(),
            take_diagram_frames=lambda video_path, seconds: [b"jpeg" for _ in seconds],
        ),
        pictures_dir=tmp_path / "pictures",
        prompt=PROMPT,
        fetch_prompt=fetch_check_prompt,
        ledger=CostLedger(tmp_path / "cost-ledger.json"),
        cost_limit_usd=limit,
        progress=progress or Progress(),
        topic=topic,
        card_seconds=card_seconds or {},
        should_stop=should_stop,
    )


def two_picks() -> list[PhotoPick]:
    return [
        PhotoPick(pick=1, why="The station is clear.", place_label="Hoover Dam, Nevada"),
        PhotoPick(pick=0, why="The pipe is clear.", place_label=""),
    ]


# --- picks ----------------------------------------------------------------------------------


def test_each_photo_card_gets_its_picked_photo_saved_with_its_credit(tmp_path: Path) -> None:
    station, pipe = run(tmp_path, stocked_commons(), FakePicker(two_picks()))
    assert station.card_id == "station"
    assert station.file == "station.jpg"
    assert station.place_label == "Hoover Dam, Nevada"
    assert station.credit_line == "Hoover Dam, Nevada · Photo: Jane Smith · CC BY 4.0"
    assert station.note is None
    assert station.credit is not None and station.credit.commons_file == "File:Dam 2.jpg"
    # The photo as downloaded, not the picker's small copy.
    pictures = tmp_path / "pictures"
    assert (pictures / "station.jpg").read_bytes() == (
        b"photo of https://upload.wikimedia.org/dam-2.jpg"
    )
    assert pipe.file == "pipe.jpg"
    assert pipe.credit_line == "Photo: Jane Smith · CC BY 4.0"
    assert (pictures / "station.json").exists() and (pictures / "pipe.json").exists()


def test_only_photo_cards_are_searched_in_plan_order(tmp_path: Path) -> None:
    commons = stocked_commons()
    pictures = run(tmp_path, commons, FakePicker(two_picks()))
    assert [p.card_id for p in pictures] == ["station", "pipe"]
    assert commons.searches == ["dam power station", "dam penstock pipe"]


def test_the_picker_is_told_the_cards_lines_and_its_named_place(tmp_path: Path) -> None:
    picker = FakePicker(two_picks())
    run(tmp_path, stocked_commons(), picker, plan=hydro_plan(named_place_or_person="Hoover Dam"))
    pipe_request = picker.calls[1][2]
    assert HYDRO_LINES[5] in pipe_request
    assert "<must_be>\nHoover Dam\n</must_be>" in pipe_request


def test_a_photo_card_without_search_words_is_searched_by_its_headline(tmp_path: Path) -> None:
    commons = stocked_commons()
    run(
        tmp_path,
        commons,
        FakePicker(two_picks()),
        plan=hydro_plan(photo_search=None),
        checker=FakeChecker([passes()]),
    )
    assert commons.searches[1] == "Steep pipe"


# --- text-card fallbacks --------------------------------------------------------------------


def rejects_every_ai_image() -> FakeChecker:
    return FakeChecker([passes(False) for _ in range(4)])


def test_a_pick_of_none_and_no_passing_ai_image_make_a_text_card_with_a_note(
    tmp_path: Path,
) -> None:
    picks = [two_picks()[0], PhotoPick(pick=-1, why="Only diagrams.", place_label="")]
    _, pipe = run(tmp_path, stocked_commons(), FakePicker(picks), checker=rejects_every_ai_image())
    assert pipe == CardPicture(
        card_id="pipe",
        file=None,
        credit_line=None,
        place_label="",
        note=(
            "No fitting free photo of dam penstock pipe, and the AI images didn't pass the "
            "check; shown with another card's photo"
        ),
        credit=None,
    )
    assert not (tmp_path / "pictures" / "pipe.jpg").exists()


def test_no_fitting_candidates_skip_the_pick_without_asking_opus(tmp_path: Path) -> None:
    commons = FakeCommons(results={"dam power station": [commons_photo(1, mime="image/png")]})
    picker = FakePicker([])
    progress = Progress()
    station, pipe = run(
        tmp_path, commons, picker, progress=progress, checker=rejects_every_ai_image()
    )
    assert station.file is None and pipe.file is None
    assert station.note is not None
    assert station.note.startswith("No fitting free photo of dam power station, and the AI")
    assert picker.calls == []
    assert commons.searches == [
        "dam power station",
        "power station",
        "dam penstock pipe",
        "penstock pipe",
    ]
    assert progress.lines[:2] == [
        "The AI image of dam power station didn't pass; making another",
        "No picture of dam power station; keeping another photo",
    ]


def test_commons_not_answering_fails_the_step_so_retry_carries_on(tmp_path: Path) -> None:
    with pytest.raises(VideoStepError) as raised:
        run(tmp_path, FakeCommons(unavailable=True), FakePicker([]))
    assert raised.value.step == "making_pictures"
    assert raised.value.reason == "Wikimedia Commons didn't answer; press Retry to carry on"


@dataclass
class CommonsRefusingSome(FakeCommons):
    """Refuses each search in ``refusals`` that many times, then answers it."""

    refusals: dict[str, int] = field(default_factory=dict)

    def photos_of(self, search_words: str, limit: int = 50) -> list[CommonsFile]:
        refusals_left = self.refusals.get(search_words, 0)
        self.refusals[search_words] = refusals_left - 1
        self.unavailable = refusals_left > 0
        return super().photos_of(search_words, limit)


def test_a_refused_card_is_set_aside_and_found_after_the_others(tmp_path: Path) -> None:
    commons = CommonsRefusingSome(
        results=stocked_commons().results, refusals={"dam power station": 1}
    )
    waits: list[float] = []
    station, pipe = run(
        tmp_path, commons, FakePicker(list(reversed(two_picks()))), sleep=waits.append
    )
    assert (station.card_id, station.file) == ("station", "station.jpg")
    assert (pipe.card_id, pipe.file) == ("pipe", "pipe.jpg")
    assert commons.searches == ["dam power station", "dam penstock pipe", "dam power station"]
    assert waits == [SECONDS_BEFORE_THE_CARDS_SET_ASIDE]


def test_a_card_still_refused_shows_its_backup_and_says_why(tmp_path: Path) -> None:
    commons = CommonsRefusingSome(
        results={**stocked_commons().results, "wide calm river": [commons_photo(4)]},
        refusals={"dam penstock pipe": 99},
    )
    plan = hydro_plan(backup_photo_search="wide calm river")
    _, pipe = run(
        tmp_path,
        commons,
        FakePicker(
            [two_picks()[0], PhotoPick(pick=0, why="A calm river.", place_label="Nile, Egypt")]
        ),
        plan=plan,
    )
    assert pipe.stand_in and pipe.file == "pipe.jpg"
    assert pipe.note == (
        f"Wikimedia was too busy to search for dam penstock pipe; showing {pipe.place_label} "
        "instead"
    )


def test_a_set_aside_card_doesnt_pay_twice_for_a_pick_that_found_nothing(tmp_path: Path) -> None:
    commons = CommonsRefusingSome(
        results={**stocked_commons().results, "penstock pipe": [commons_photo(4)]},
        refusals={"penstock pipe": 1},
    )
    nothing = PhotoPick(pick=-1, place_label="", why="none shows it")
    picker = FakePicker([two_picks()[0], nothing, two_picks()[1]])
    _, pipe = run(tmp_path, commons, picker)
    assert pipe.file == "pipe.jpg" and not pipe.stand_in
    assert len(picker.calls) == 3


def test_ai_images_that_didnt_pass_arent_bought_again_for_a_set_aside_card(
    tmp_path: Path,
) -> None:
    commons = CommonsRefusingSome(
        results={
            "dam power station": [commons_photo(1), commons_photo(2)],
            "wide calm river": [commons_photo(4)],
        },
        refusals={"wide calm river": 1},
    )
    maker = FakeImageMaker()
    _, pipe = run(
        tmp_path,
        commons,
        FakePicker(
            [two_picks()[0], PhotoPick(pick=0, why="A calm river.", place_label="Nile, Egypt")]
        ),
        plan=hydro_plan(backup_photo_search="wide calm river"),
        image_maker=maker,
        checker=FakeChecker([passes(False), passes(False)]),
    )
    assert pipe.stand_in
    assert len(maker.prompts) == 2


def test_a_stop_while_commons_is_busy_stops_the_step(tmp_path: Path) -> None:
    commons = FakeCommons(unavailable=True)
    with pytest.raises(VideoStoppedError):
        run(tmp_path, commons, FakePicker([]), should_stop=lambda: len(commons.searches) >= 2)
    assert len(commons.searches) == 2


def test_a_pick_opus_couldnt_make_fails_the_step_with_the_reason(tmp_path: Path) -> None:
    with pytest.raises(VideoStepError) as raised:
        run(tmp_path, stocked_commons(), FailingPicker("truncated"))
    assert raised.value.step == "making_pictures"
    assert raised.value.reason == (
        "Couldn't pick a photo (Opus's answer was cut off); press Retry to carry on"
    )


@dataclass
class CommonsDownAfterTheFirstCard(FakeCommons):
    def photos_of(self, search_words: str, limit: int = 50) -> list[CommonsFile]:
        if self.searches:
            self.unavailable = True
        return super().photos_of(search_words, limit)


def test_an_outage_keeps_the_cards_already_found_for_the_retry(tmp_path: Path) -> None:
    with pytest.raises(VideoStepError):
        run(tmp_path, CommonsDownAfterTheFirstCard(results=stocked_commons().results),
            FakePicker(two_picks()))  # fmt: skip
    assert (tmp_path / "pictures" / "station.json").exists()
    assert not (tmp_path / "pictures" / "pipe.json").exists()
    commons, picker = stocked_commons(), FakePicker([two_picks()[1]])
    station, pipe = run(tmp_path, commons, picker)
    assert commons.searches == ["dam penstock pipe"]  # the station card is reused
    assert station.file == "station.jpg" and pipe.file == "pipe.jpg"


# --- resume ---------------------------------------------------------------------------------


def test_a_resume_reuses_saved_cards_without_searching_or_paying(tmp_path: Path) -> None:
    first = run(tmp_path, stocked_commons(), FakePicker(two_picks()))
    commons, picker = stocked_commons(), FakePicker([])
    again = run(tmp_path, commons, picker)
    assert again == first
    assert commons.searches == [] and picker.calls == []


def test_a_saved_none_is_reused_too(tmp_path: Path) -> None:
    picks = [two_picks()[0], PhotoPick(pick=-1, why="Only diagrams.", place_label="")]
    first = run(tmp_path, stocked_commons(), FakePicker(picks), checker=rejects_every_ai_image())
    picker = FakePicker([])
    assert run(tmp_path, stocked_commons(), picker) == first
    assert picker.calls == []


def test_a_card_whose_search_changed_is_found_again(tmp_path: Path) -> None:
    run(tmp_path, stocked_commons(), FakePicker(two_picks()))
    commons = stocked_commons()
    commons.results["penstock"] = [commons_photo(4)]
    picker = FakePicker([PhotoPick(pick=0, why="Pipe.", place_label="")])
    station, pipe = run(tmp_path, commons, picker, plan=hydro_plan(photo_search="penstock"))
    assert commons.searches == ["penstock"]
    assert station.file == "station.jpg"
    assert pipe.credit is not None and pipe.credit.commons_file == "File:Dam 4.jpg"


def test_a_card_whose_named_place_changed_is_found_again(tmp_path: Path) -> None:
    run(tmp_path, stocked_commons(), FakePicker(two_picks()))
    commons = stocked_commons()
    picker = FakePicker([PhotoPick(pick=0, why="Pipe.", place_label="")])
    run(tmp_path, commons, picker, plan=hydro_plan(named_place_or_person="Hoover Dam"))
    assert commons.searches == ["dam penstock pipe"]


def test_a_card_whose_photo_went_missing_is_found_again(tmp_path: Path) -> None:
    run(tmp_path, stocked_commons(), FakePicker(two_picks()))
    (tmp_path / "pictures" / "pipe.jpg").unlink()
    commons = stocked_commons()
    run(tmp_path, commons, FakePicker([PhotoPick(pick=0, why="Pipe.", place_label="")]))
    assert commons.searches == ["dam penstock pipe"]


def test_an_unreadable_record_is_found_again(tmp_path: Path) -> None:
    run(tmp_path, stocked_commons(), FakePicker(two_picks()))
    (tmp_path / "pictures" / "pipe.json").write_text("{half a rec")
    commons = stocked_commons()
    run(tmp_path, commons, FakePicker([PhotoPick(pick=0, why="Pipe.", place_label="")]))
    assert commons.searches == ["dam penstock pipe"]


def test_commons_not_answering_is_not_saved_so_a_retry_searches_again(tmp_path: Path) -> None:
    with pytest.raises(VideoStepError):
        run(tmp_path, FakeCommons(unavailable=True), FakePicker([]))
    commons = stocked_commons()
    station, _ = run(tmp_path, commons, FakePicker(two_picks()))
    assert commons.searches == ["dam power station", "dam penstock pipe"]
    assert station.file == "station.jpg"


def test_a_failed_pick_is_not_saved_so_a_retry_asks_again(tmp_path: Path) -> None:
    with pytest.raises(VideoStepError):
        run(tmp_path, stocked_commons(), FailingPicker("timeout"))
    picker = FakePicker(two_picks())
    run(tmp_path, stocked_commons(), picker)
    assert len(picker.calls) == 2


def test_two_cards_never_get_the_same_commons_photo(tmp_path: Path) -> None:
    same_results = [commons_photo(1), commons_photo(2)]
    commons = FakeCommons(
        results={"dam power station": same_results, "dam penstock pipe": same_results}
    )
    picks = [
        PhotoPick(pick=0, why="Station.", place_label=""),
        PhotoPick(pick=0, why="Pipe.", place_label=""),
    ]
    picker = FakePicker(picks)
    station, pipe = run(tmp_path, commons, picker)
    assert station.credit is not None and station.credit.commons_file == "File:Dam 1.jpg"
    assert pipe.credit is not None and pipe.credit.commons_file == "File:Dam 2.jpg"
    assert "Dam 1.jpg" not in picker.calls[1][2]
    assert len(picker.calls[1][3]) == 1  # only the photo no other card uses


def test_a_saved_card_whose_photo_another_card_now_uses_is_found_again(tmp_path: Path) -> None:
    same_results = [commons_photo(1), commons_photo(2)]
    commons = FakeCommons(results={"dam penstock pipe": same_results})
    only_pipe = hydro_plan()
    only_pipe = only_pipe.model_copy(
        update={"cards": [card for card in only_pipe.cards if card.id != "station"]}
    )
    run(tmp_path, commons, FakePicker([PhotoPick(pick=0, why="Pipe.", place_label="")]),
        plan=only_pipe)  # fmt: skip
    # Now the station card comes first and picks the photo the saved pipe card holds.
    commons = FakeCommons(
        results={"dam power station": same_results, "dam penstock pipe": same_results}
    )
    picks = [
        PhotoPick(pick=0, why="Station.", place_label=""),
        PhotoPick(pick=0, why="Pipe.", place_label=""),
    ]
    station, pipe = run(tmp_path, commons, FakePicker(picks))
    assert station.credit is not None and station.credit.commons_file == "File:Dam 1.jpg"
    assert pipe.credit is not None and pipe.credit.commons_file == "File:Dam 2.jpg"
    assert commons.searches == ["dam power station", "dam penstock pipe"]


# --- cost and stopping ----------------------------------------------------------------------


def test_the_cost_limit_is_checked_before_each_pick(tmp_path: Path) -> None:
    # One candidate's worst case is about $0.14: the first fits under $0.20, but after it cost
    # $0.10 the second doesn't.
    commons = FakeCommons(
        results={"dam power station": [commons_photo(1)], "dam penstock pipe": [commons_photo(3)]}
    )
    picker = FakePicker(two_picks(), cost_usd=0.10)
    picker.picks[0] = PhotoPick(pick=0, why="Station.", place_label="")
    with pytest.raises(CostLimitReachedError):
        run(tmp_path, commons, picker, limit=0.20)
    assert len(picker.calls) == 1
    assert (tmp_path / "pictures" / "station.json").exists()  # kept for the retry


def test_a_stop_between_cards_stops_the_step_keeping_what_was_found(tmp_path: Path) -> None:
    checks: list[bool] = []

    def stop_after_the_first_card() -> bool:
        checks.append(True)
        return len(checks) > 1

    picker = FakePicker(two_picks())
    with pytest.raises(VideoStoppedError):
        run(tmp_path, stocked_commons(), picker, should_stop=stop_after_the_first_card)
    assert len(picker.calls) == 1
    assert (tmp_path / "pictures" / "station.json").exists()


# --- the credit line ------------------------------------------------------------------------


def test_the_credit_line_names_the_place_the_creator_and_the_licence() -> None:
    credit = commons_photo_credit(CommonsCandidate(commons_photo(1), qid=None))
    assert card_credit_line(credit, "Itaipu Dam, Brazil") == (
        "Itaipu Dam, Brazil · Photo: Jane Smith · CC BY 4.0"
    )
    assert card_credit_line(credit, "") == "Photo: Jane Smith · CC BY 4.0"


def test_a_photo_with_no_creator_is_credited_to_wikimedia_commons() -> None:
    credit = commons_photo_credit(CommonsCandidate(commons_photo(1, artist=None), qid=None))
    assert card_credit_line(credit, "") == "Photo: Wikimedia Commons · CC BY 4.0"


def test_a_long_creator_is_shortened_to_fit_under_the_card() -> None:
    long_name = "The Bureau of Reclamation Lower Colorado Region Photography Archive Team"
    credit = commons_photo_credit(CommonsCandidate(commons_photo(1, artist=long_name), qid=None))
    line = card_credit_line(credit, "Hoover Dam, Nevada")
    assert len(line) <= 90
    assert line.startswith("Hoover Dam, Nevada · Photo: The Bureau")
    assert line.endswith("… · CC BY 4.0")


def test_unused_plan_cards_are_left_alone(tmp_path: Path) -> None:
    plan = CardPlan(
        title="T",
        parts=[[1, 2, 3, 4, 5, 6]],
        cards=[make_card("all", [1, 2, 3, 4, 5, 6], kind="text", headline="Why")],
    )
    assert run(tmp_path, FakeCommons(), FakePicker([]), plan=plan) == []


# --- the simpler search ---------------------------------------------------------------------


def test_a_search_that_finds_nothing_is_tried_again_with_a_simpler_search(tmp_path: Path) -> None:
    commons = FakeCommons(
        results={"dam power station": [commons_photo(1)], "copper winding": [commons_photo(5)]}
    )
    plan = hydro_plan(photo_search="generator stator copper winding")
    picks = [
        PhotoPick(pick=0, why="Station.", place_label=""),
        PhotoPick(pick=0, why="Coils.", place_label=""),
    ]
    image_maker = FakeImageMaker()
    progress = Progress()
    _, pipe = run(
        tmp_path,
        commons,
        FakePicker(picks),
        plan=plan,
        image_maker=image_maker,
        progress=progress,
    )
    assert commons.searches[1:] == ["generator stator copper winding", "copper winding"]
    assert progress.lines[-1] == "Found a photo of copper winding on Commons"
    assert pipe.credit is not None and pipe.credit.commons_file == "File:Dam 5.jpg"
    assert image_maker.prompts == []
    # Saved under the card's own search, so a resume finds it.
    commons = FakeCommons()
    again = run(tmp_path, commons, FakePicker([]), plan=plan)
    assert again[1] == pipe and commons.searches == []


def test_the_simpler_search_keeps_the_videos_subject(tmp_path: Path) -> None:
    commons = FakeCommons(
        results={"dam power station": [commons_photo(1)], "concrete arch dam": [commons_photo(5)]}
    )
    plan = hydro_plan(photo_search="tall concrete arch dam")
    picks = [
        PhotoPick(pick=0, why="Station.", place_label=""),
        PhotoPick(pick=0, why="Arch dam.", place_label=""),
    ]
    run(tmp_path, commons, FakePicker(picks), plan=plan, topic="How hydro electric dams work")
    assert commons.searches[1:] == ["tall concrete arch dam", "concrete arch dam"]


def test_a_named_place_is_last_searched_by_its_name_alone(tmp_path: Path) -> None:
    # The borders run (2026-12-09): "Baarle-Nassau border front door" and its simpler search
    # found nothing, though Commons has 132 licence-clean photos of Baarle-Nassau.
    commons = FakeCommons(
        results={"dam power station": [commons_photo(1)], "Baarle-Nassau": [commons_photo(5)]}
    )
    plan = hydro_plan(
        photo_search="Baarle-Nassau border front door", named_place_or_person="Baarle-Nassau"
    )
    picks = [
        PhotoPick(pick=0, why="Station.", place_label=""),
        PhotoPick(pick=0, why="The town.", place_label="Baarle-Nassau"),
    ]
    _, door = run(tmp_path, commons, FakePicker(picks), plan=plan)
    assert commons.searches[1:] == [
        "Baarle-Nassau border front door",
        "Baarle-Nassau front door",  # the simpler search
        "Baarle-Nassau",
    ]
    assert door.credit is not None and door.credit.commons_file == "File:Dam 5.jpg"


def test_a_card_naming_no_place_has_no_place_name_search(tmp_path: Path) -> None:
    commons = FakeCommons(
        results={"dam power station": [commons_photo(1)], "arch dam": [commons_photo(2)]}
    )
    plan = hydro_plan(photo_search="tall concrete arch dam")
    picks = [
        PhotoPick(pick=0, why="Station.", place_label=""),
        PhotoPick(pick=0, why="Arch dam.", place_label=""),
    ]
    run(tmp_path, commons, FakePicker(picks), plan=plan)
    assert commons.searches[1:] == ["tall concrete arch dam", "arch dam"]


def test_a_pick_of_none_is_also_tried_again_with_a_simpler_search(tmp_path: Path) -> None:
    commons = FakeCommons(
        results={
            "dam power station": [commons_photo(1)],
            "tall concrete arch dam": [commons_photo(2)],
            "arch dam": [commons_photo(3)],
        }
    )
    picks = [
        PhotoPick(pick=0, why="Station.", place_label=""),
        PhotoPick(pick=-1, why="Too dark.", place_label=""),
        PhotoPick(pick=0, why="Arch dam.", place_label=""),
    ]
    plan = hydro_plan(photo_search="tall concrete arch dam")
    _, pipe = run(tmp_path, commons, FakePicker(picks), plan=plan)
    assert pipe.credit is not None and pipe.credit.commons_file == "File:Dam 3.jpg"


# --- AI images ------------------------------------------------------------------------------


def nothing_for_the_pipe() -> FakeCommons:
    return FakeCommons(results={"dam power station": [commons_photo(1)]})


def station_pick() -> FakePicker:
    return FakePicker([PhotoPick(pick=0, why="Station.", place_label="")])


def passes(yes: bool = True) -> AiImageCheck:
    return AiImageCheck(fit_to_show=yes, why="A steep pipe, no text.")


def test_a_card_with_no_photo_gets_a_checked_ai_image(tmp_path: Path) -> None:
    image_maker = FakeImageMaker()
    progress = Progress()
    _, pipe = run(
        tmp_path,
        nothing_for_the_pipe(),
        station_pick(),
        image_maker=image_maker,
        checker=FakeChecker([passes()]),
        progress=progress,
    )
    assert pipe == CardPicture(
        card_id="pipe",
        file="pipe.png",
        credit_line="AI image",
        place_label="",
        note=None,
        credit=None,
        ai_model="bytedance-seed/seedream-5-5",
    )
    assert (tmp_path / "pictures" / "pipe.png").read_bytes() == b"png 1"
    assert len(image_maker.prompts) == 1
    assert progress.lines[-1] == "Made an AI image of dam penstock pipe"


def test_a_rejected_ai_image_is_made_once_more(tmp_path: Path) -> None:
    image_maker = FakeImageMaker()
    _, pipe = run(
        tmp_path,
        nothing_for_the_pipe(),
        station_pick(),
        image_maker=image_maker,
        checker=FakeChecker([passes(False), passes()]),
    )
    assert pipe.file == "pipe.png" and pipe.ai_model is not None
    assert (tmp_path / "pictures" / "pipe.png").read_bytes() == b"png 2"


def test_two_rejected_ai_images_make_a_text_card_with_a_note(tmp_path: Path) -> None:
    _, pipe = run(
        tmp_path,
        nothing_for_the_pipe(),
        station_pick(),
        checker=FakeChecker([passes(False), passes(False)]),
    )
    assert pipe.file is None and pipe.ai_model is None
    assert pipe.note == (
        "No fitting free photo of dam penstock pipe, and the AI images didn't pass the check; "
        "shown with another card's photo"
    )
    assert not (tmp_path / "pictures" / "pipe.png").exists()


def test_a_named_place_never_gets_an_ai_image(tmp_path: Path) -> None:
    image_maker = FakeImageMaker()
    _, pipe = run(
        tmp_path,
        nothing_for_the_pipe(),
        station_pick(),
        plan=hydro_plan(named_place_or_person="Hoover Dam"),
        image_maker=image_maker,
    )
    assert pipe.file is None
    assert pipe.note == (
        "No fitting free photo of dam penstock pipe (an AI image may not stand in for "
        "Hoover Dam); shown with another card's photo"
    )
    assert image_maker.prompts == []


def test_a_map_never_gets_an_ai_image(tmp_path: Path) -> None:
    image_maker = FakeImageMaker()
    _, pipe = run(
        tmp_path,
        nothing_for_the_pipe(),
        station_pick(),
        plan=hydro_plan(shows_border_or_map=True),
        image_maker=image_maker,
    )
    assert pipe.file is None
    assert pipe.note is not None and "invent the borders" in pipe.note
    assert image_maker.prompts == []


def test_a_resume_reuses_the_ai_image_without_paying(tmp_path: Path) -> None:
    first = run(tmp_path, nothing_for_the_pipe(), station_pick(), checker=FakeChecker([passes()]))
    image_maker, checker = FakeImageMaker(), FakeChecker()
    again = run(tmp_path, FakeCommons(), FakePicker([]), image_maker=image_maker, checker=checker)
    assert again == first
    assert image_maker.prompts == [] and checker.steps == []


def test_a_resume_reuses_two_rejections_without_paying(tmp_path: Path) -> None:
    first = run(
        tmp_path,
        nothing_for_the_pipe(),
        station_pick(),
        checker=FakeChecker([passes(False), passes(False)]),
    )
    image_maker = FakeImageMaker()
    again = run(tmp_path, FakeCommons(), FakePicker([]), image_maker=image_maker)
    assert again == first and image_maker.prompts == []


def test_an_ai_image_that_couldnt_be_made_fails_the_step_and_a_retry_tries_again(
    tmp_path: Path,
) -> None:
    failing = FakeImageMaker(failures=[MediaCallError("timeout", "request timed out", None)])
    with pytest.raises(VideoStepError) as raised:
        run(tmp_path, nothing_for_the_pipe(), station_pick(), image_maker=failing)
    assert raised.value.step == "making_pictures"
    assert raised.value.reason == (
        "Couldn't make an AI image (Seedream didn't make the image); press Retry to carry on"
    )
    assert not (tmp_path / "pictures" / "pipe.json").exists()
    image_maker = FakeImageMaker()
    _, pipe = run(
        tmp_path,
        nothing_for_the_pipe(),
        FakePicker([]),
        image_maker=image_maker,
        checker=FakeChecker([passes()]),
    )
    assert pipe.file == "pipe.png" and len(image_maker.prompts) == 1


def test_a_text_card_saved_before_ai_images_is_found_again(tmp_path: Path) -> None:
    pictures = tmp_path / "pictures"
    pictures.mkdir()
    old_record = SavedCardPicture(
        photo_search="dam penstock pipe",
        named_place_or_person=None,
        picture=CardPicture(
            card_id="pipe",
            file=None,
            credit_line=None,
            place_label="",
            note="No fitting free photo of dam penstock pipe; shown with another card's photo",
            credit=None,
        ),
    )
    record = old_record.model_dump(mode="json")
    del record["ai_image_considered"]  # written by the code before AI images
    (pictures / "pipe.json").write_text(json.dumps(record))
    image_maker = FakeImageMaker()
    _, pipe = run(
        tmp_path,
        nothing_for_the_pipe(),
        station_pick(),
        image_maker=image_maker,
        checker=FakeChecker([passes()]),
    )
    assert pipe.file == "pipe.png" and len(image_maker.prompts) == 1


def test_a_text_card_saved_under_older_search_rules_is_found_again(tmp_path: Path) -> None:
    # The borders run's text cards were saved before the place-name search existed.
    pictures = tmp_path / "pictures"
    pictures.mkdir()
    plan = hydro_plan(
        photo_search="Baarle-Nassau border front door", named_place_or_person="Baarle-Nassau"
    )
    old_record = SavedCardPicture(
        photo_search="Baarle-Nassau border front door",
        named_place_or_person="Baarle-Nassau",
        picture=CardPicture(
            card_id="pipe",
            file=None,
            credit_line=None,
            place_label="",
            note="No fitting free photo (an AI image may not stand in for Baarle-Nassau)",
            credit=None,
        ),
        ai_image_considered=True,
    )
    record = old_record.model_dump(mode="json")
    del record["search_rules"]  # written by the code before the place-name search
    (pictures / "pipe.json").write_text(json.dumps(record))
    commons = FakeCommons(
        results={"dam power station": [commons_photo(1)], "Baarle-Nassau": [commons_photo(5)]}
    )
    picks = [
        PhotoPick(pick=0, why="Station.", place_label=""),
        PhotoPick(pick=0, why="The town.", place_label="Baarle-Nassau"),
    ]
    _, door = run(tmp_path, commons, FakePicker(picks), plan=plan)
    assert door.file == "pipe.jpg"


def test_a_place_label_from_the_first_search_survives_the_simpler_search(tmp_path: Path) -> None:
    # The first search's "none" says the photos are all of Aswan; the simpler search's "none"
    # says nothing. Aswan must still keep the AI image away.
    commons = FakeCommons(
        results={
            "dam power station": [commons_photo(1)],
            "tall concrete arch dam": [commons_photo(2)],
            "arch dam": [commons_photo(3)],
        }
    )
    picks = [
        PhotoPick(pick=0, why="Station.", place_label=""),
        PhotoPick(pick=-1, why="Only the Aswan dam.", place_label="Aswan High Dam, Egypt"),
        PhotoPick(pick=-1, why="Too dark.", place_label=""),
    ]
    image_maker = FakeImageMaker()
    _, pipe = run(
        tmp_path,
        commons,
        FakePicker(picks),
        plan=hydro_plan(photo_search="tall concrete arch dam"),
        image_maker=image_maker,
    )
    assert pipe.file is None
    assert pipe.note == (
        "No fitting free photo of tall concrete arch dam (an AI image may not stand in for "
        "Aswan High Dam, Egypt); shown with another card's photo"
    )
    assert image_maker.prompts == []


def test_a_photo_search_naming_a_country_never_gets_an_ai_image(tmp_path: Path) -> None:
    # The plan forgot to set the named place; the capital letter still keeps the AI away.
    image_maker = FakeImageMaker()
    _, pipe = run(
        tmp_path,
        FakeCommons(results={"dam power station": [commons_photo(1)]}),
        station_pick(),
        plan=hydro_plan(photo_search="dam spillway Nigeria"),
        image_maker=image_maker,
    )
    assert pipe.file is None
    assert pipe.note is not None and "Nigeria" in pipe.note
    assert image_maker.prompts == []


# --- real photos first, AI clips for the gaps -----------------------------------------------


def commons_with_only_the_pipe() -> FakeCommons:
    """No photo of the power station, so its card may have an AI clip."""
    return FakeCommons(results={"dam penstock pipe": [commons_photo(3)]})


PIPE_PICK = PhotoPick(pick=0, why="The pipe is clear.", place_label="")


def test_a_card_with_a_fitting_photo_gets_no_ai_clip(tmp_path: Path) -> None:
    clips = FakeClipMaker()
    station, pipe = run(tmp_path, stocked_commons(), FakePicker(two_picks()), clip_maker=clips)
    assert station.file == "station.jpg" and station.clip_file is None
    assert pipe.file == "pipe.jpg" and pipe.clip_file is None
    assert clips.prompts == []


def test_a_card_with_no_photo_gets_an_ai_clip(tmp_path: Path) -> None:
    clips = FakeClipMaker()
    station, pipe = run(
        tmp_path,
        commons_with_only_the_pipe(),
        FakePicker([PIPE_PICK]),
        clip_maker=clips,
        checker=FakeChecker([passes()]),
        card_seconds={"station": 5.0, "pipe": 5.0},
    )
    assert station.clip_file == "station.mp4" and station.file == "station.jpg"
    assert station.credit_line == "AI video" and station.ai_model == "google/veo-3.1-lite"
    assert station.clip_seconds == 4.0
    assert pipe.clip_file is None and pipe.file == "pipe.jpg"
    assert len(clips.prompts) == 1


def test_a_place_the_photo_pick_named_keeps_ai_clips_away(tmp_path: Path) -> None:
    clips = FakeClipMaker()
    none_but_hoover = PhotoPick(pick=-1, why="Maps.", place_label="Hoover Dam, Nevada")
    commons = FakeCommons(
        results={"dam power station": [commons_photo(1)], "dam penstock pipe": [commons_photo(3)]}
    )
    run(tmp_path, commons, FakePicker([none_but_hoover, PIPE_PICK]), clip_maker=clips)
    assert clips.prompts == []


def test_a_card_whose_clip_didnt_pass_gets_an_ai_image(tmp_path: Path) -> None:
    station, _ = run(
        tmp_path,
        commons_with_only_the_pipe(),
        FakePicker([PIPE_PICK]),
        clip_maker=FakeClipMaker(),
        checker=FakeChecker([passes(False), passes(False), passes()]),
    )
    assert station.clip_file is None and station.file == "station.png"


def test_a_saved_clip_is_reused_on_retry(tmp_path: Path) -> None:
    run(
        tmp_path,
        commons_with_only_the_pipe(),
        FakePicker([PIPE_PICK]),
        clip_maker=FakeClipMaker(),
        checker=FakeChecker([passes()]),
    )
    again, commons = FakeClipMaker(), commons_with_only_the_pipe()
    station, _ = run(tmp_path, commons, FakePicker([]), clip_maker=again)
    assert station.clip_file == "station.mp4"
    assert again.prompts == [] and commons.searches == []


def test_a_card_whose_clip_didnt_pass_isnt_searched_or_tried_again_on_retry(
    tmp_path: Path,
) -> None:
    run(
        tmp_path,
        commons_with_only_the_pipe(),
        FakePicker([PIPE_PICK]),
        clip_maker=FakeClipMaker(),
        checker=FakeChecker([passes(False), passes(False), passes()]),
    )
    # As if the AI image had failed after the clips: no picture saved.
    (tmp_path / "pictures" / "station.json").unlink()
    again, commons = FakeClipMaker(), commons_with_only_the_pipe()
    station, _ = run(
        tmp_path, commons, FakePicker([]), clip_maker=again, checker=FakeChecker([passes()])
    )
    assert again.prompts == []  # the clip isn't paid for again
    assert commons.searches == []  # nor the photo search
    assert station.file == "station.png"


def test_a_turned_down_clip_with_no_money_for_a_remake_isnt_bought_again_on_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agents.video.cards.ai_card_clips.AI_CLIP_MOST_USD_PER_RUN", 0.12)
    first = FakeClipMaker()
    run(
        tmp_path,
        commons_with_only_the_pipe(),
        FakePicker([PIPE_PICK]),
        clip_maker=first,
        checker=FakeChecker([passes(False), passes()]),
    )
    assert len(first.prompts) == 1
    (tmp_path / "pictures" / "station.json").unlink()  # as if the run stopped before its image
    again = FakeClipMaker()
    run(
        tmp_path,
        commons_with_only_the_pipe(),
        FakePicker([]),
        clip_maker=again,
        checker=FakeChecker([passes()]),
    )
    assert again.prompts == []


def test_a_long_list_is_cut_to_the_most_promising_before_downloading(tmp_path: Path) -> None:
    commons = FakeCommons(
        results={
            "dam power station": [commons_photo(n) for n in range(1, 31)],
            "dam penstock pipe": [commons_photo(40)],
        }
    )

    @dataclass
    class ShortlistingPicker(FakePicker):
        def structured_with_usage[T: BaseModel](
            self,
            step: StepName,
            *,
            system: str,
            user: str,
            schema: type[T],
            images: Sequence[str] = (),
        ) -> StructuredResult[T]:
            if step == SHORTLIST_PHOTOS_STEP:
                return StructuredResult(schema.model_validate({"keep": [29]}), USAGE)
            return super().structured_with_usage(
                step, system=system, user=user, schema=schema, images=images
            )

    station, _ = run(tmp_path, commons, ShortlistingPicker([PIPE_PICK, PIPE_PICK]))
    assert station.credit is not None and station.credit.commons_file == "File:Dam 30.jpg"
    assert len(commons.downloaded) == 5  # the shortlisted one, the first three, and the pipe


def test_what_a_photo_search_cost_goes_on_the_videos_ledger(tmp_path: Path) -> None:
    class PaidCommons(FakeCommons):
        def photos_of(
            self, search_words: str, limit: int = GENERIC_PHOTO_RESULTS
        ) -> list[CommonsFile]:
            add_cost("exa", 0.02)
            return super().photos_of(search_words, limit)

    run(tmp_path, PaidCommons(results=stocked_commons().results), FakePicker(two_picks()))
    ledger = CostLedger(tmp_path / "cost-ledger.json")
    assert ledger.openrouter_and_exa_usd() == pytest.approx(0.04)
    assert ledger.openrouter_usd() == 0.0


# --- real clips before everything else --------------------------------------------------------


def test_a_real_clip_comes_first_and_is_credited_to_its_creator(tmp_path: Path) -> None:
    commons = stocked_commons()
    clips = FakeClipMaker()
    source = FakeSource(results={"dam power station": [real_clip("File:Dam.webm")]})
    station, pipe = run(
        tmp_path,
        commons,
        FakePicker(two_picks()[1:]),
        plan=hydro_plan(named_place_or_person="Hoover Dam"),
        clip_maker=clips,
        real_clips=source,
        checker=FakeChecker([RealClipPick(pick=0, why="Clear."), RealClipPick(pick=-1, why="")]),
    )
    assert station.clip_file == "station.mp4" and station.file == "station.jpg"
    assert station.credit_line == "Video: Jane Doe · CC0"
    assert station.credit is not None and station.credit.commons_file == "File:Dam.webm"
    assert station.ai_model is None
    assert clips.prompts == []  # no AI clip once a real one is found
    assert pipe.file == "pipe.jpg"  # no real clip for the pipe: a Commons photo
    assert commons.searches == ["dam penstock pipe"]


def test_a_source_not_answering_moves_on_to_photos(tmp_path: Path) -> None:
    station, _ = run(
        tmp_path,
        stocked_commons(),
        FakePicker(two_picks()),
        real_clips=FakeSource(unavailable=True),
    )
    assert station.file == "station.jpg" and station.clip_file is None


def test_a_card_with_no_real_clip_isnt_searched_again_on_retry(tmp_path: Path) -> None:
    plan = hydro_plan(named_place_or_person="Hoover Dam")
    run(tmp_path, stocked_commons(), FakePicker(two_picks()), plan=plan, real_clips=FakeSource())
    again = FakeSource()
    (tmp_path / "pictures" / "station.json").unlink()  # as if its photo search had failed
    run(tmp_path, stocked_commons(), FakePicker(two_picks()), plan=plan, real_clips=again)
    assert again.searches == []


def test_a_card_left_without_a_clip_for_lack_of_credit_gets_one_on_retry(tmp_path: Path) -> None:
    broke = FakeClipMaker(start_error=MediaCallError("credits", "no credit", 402))
    run(
        tmp_path,
        commons_with_only_the_pipe(),
        FakePicker([PIPE_PICK]),
        clip_maker=broke,
        checker=FakeChecker([passes()]),
    )
    (tmp_path / "pictures" / "station.json").unlink()  # as if Retry needed its picture again
    topped_up = FakeClipMaker()
    station, _ = run(
        tmp_path,
        commons_with_only_the_pipe(),
        FakePicker([]),
        clip_maker=topped_up,
        checker=FakeChecker([passes()]),
    )
    assert len(topped_up.prompts) == 1 and station.clip_file == "station.mp4"


# --- stand-ins: the next closest real photo ---------------------------------------------------

ASWAN_CARD: dict[str, object] = {
    "photo_search": "Aswan High Dam spillway",
    "named_place_or_person": "Aswan High Dam",
    "backup_photo_search": "Nile river Egypt",
}


def commons_with_only_the_nile() -> FakeCommons:
    return FakeCommons(
        results={
            "dam power station": [commons_photo(1)],
            "Nile river Egypt": [commons_photo(7)],
        }
    )


def station_then(*picks: PhotoPick) -> FakePicker:
    return FakePicker([PhotoPick(pick=0, why="Station.", place_label=""), *picks])


NILE_PICK = PhotoPick(pick=0, why="The river it is on.", place_label="Nile at Luxor, Egypt")


def test_a_named_place_with_no_photo_gets_the_next_closest_photo(tmp_path: Path) -> None:
    commons = commons_with_only_the_nile()
    _, pipe = run(tmp_path, commons, station_then(NILE_PICK), plan=hydro_plan(**ASWAN_CARD))
    assert commons.searches[-1] == "Nile river Egypt"
    assert pipe.file == "pipe.jpg" and pipe.stand_in
    assert pipe.place_label == "Nile at Luxor, Egypt"
    assert pipe.note == (
        "No fitting free photo of Aswan High Dam spillway; showing Nile at Luxor, Egypt instead"
    )


def test_the_picker_knows_a_stand_in_neednt_be_the_named_place(tmp_path: Path) -> None:
    picker = station_then(NILE_PICK)
    run(tmp_path, commons_with_only_the_nile(), picker, plan=hydro_plan(**ASWAN_CARD))
    station_request, stand_in_request = (call[2] for call in picker.calls)
    assert "<stand_in_for>\n\n</stand_in_for>" in station_request
    assert "<stand_in_for>\nAswan High Dam spillway\n</stand_in_for>" in stand_in_request
    assert "<must_be>\n\n</must_be>" in stand_in_request
    assert "<card_should_show>\nNile river Egypt\n</card_should_show>" in stand_in_request


def test_a_stand_in_that_cant_say_what_it_shows_isnt_used(tmp_path: Path) -> None:
    unlabelled = NILE_PICK.model_copy(update={"place_label": ""})
    _, pipe = run(
        tmp_path,
        commons_with_only_the_nile(),
        station_then(unlabelled),
        plan=hydro_plan(**ASWAN_CARD),
    )
    assert pipe.file is None
    assert pipe.note is not None and pipe.note.endswith("shown with another card's photo")


def test_a_stand_in_is_searched_more_simply_when_its_search_finds_nothing(tmp_path: Path) -> None:
    commons = commons_with_only_the_nile()
    commons.results["river Egypt"] = [commons_photo(8)]
    plan = hydro_plan(**{**ASWAN_CARD, "backup_photo_search": "wide calm river Egypt"})
    _, pipe = run(tmp_path, commons, station_then(NILE_PICK), plan=plan)
    assert commons.searches[-2:] == ["wide calm river Egypt", "river Egypt"]
    assert pipe.stand_in


def test_a_card_whose_ai_images_fail_gets_a_stand_in_too(tmp_path: Path) -> None:
    _, pipe = run(
        tmp_path,
        commons_with_only_the_nile(),
        station_then(NILE_PICK),
        plan=hydro_plan(backup_photo_search="Nile river Egypt"),
        checker=rejects_every_ai_image(),
    )
    assert pipe.stand_in and pipe.ai_model is None


def test_a_saved_stand_in_is_reused_until_its_search_changes(tmp_path: Path) -> None:
    plan = hydro_plan(**ASWAN_CARD)
    run(tmp_path, commons_with_only_the_nile(), station_then(NILE_PICK), plan=plan)
    again = commons_with_only_the_nile()
    run(tmp_path, again, FakePicker([]), plan=plan)
    assert again.searches == []

    changed = hydro_plan(**{**ASWAN_CARD, "backup_photo_search": "desert Egypt"})
    again.results["desert Egypt"] = [commons_photo(9)]
    _, pipe = run(tmp_path, again, FakePicker([NILE_PICK]), plan=changed)
    assert pipe.credit is not None and pipe.credit.commons_file == "File:Dam 9.jpg"


def test_a_shorter_search_is_still_judged_by_what_the_card_should_show(tmp_path: Path) -> None:
    # A search cut down to "Egypt" found camels, which passed as "Egypt" (2026-12-16).
    commons = commons_with_only_the_nile()
    commons.results["dam spillway"] = [commons_photo(4)]
    commons.results["Aswan High Dam"] = [commons_photo(5)]
    no = PhotoPick(pick=-1, why="Not it.", place_label="")
    picker = station_then(no, NILE_PICK)
    _, pipe = run(tmp_path, commons, picker, plan=hydro_plan(**ASWAN_CARD))
    place_alone_request = picker.calls[1][2]
    assert "<card_should_show>\nAswan High Dam spillway\n</card_should_show>" in (
        place_alone_request
    )
    assert pipe.stand_in


def test_a_simpler_search_is_judged_by_the_cards_own_search(tmp_path: Path) -> None:
    commons = FakeCommons(
        results={"dam power station": [commons_photo(1)], "copper winding": [commons_photo(5)]}
    )
    coils = PhotoPick(pick=0, why="Coils.", place_label="")
    picker = station_then(coils)
    run(tmp_path, commons, picker, plan=hydro_plan(photo_search="generator stator copper winding"))
    expected = "<card_should_show>\ngenerator stator copper winding\n</card_should_show>"
    assert expected in picker.calls[1][2]


def test_a_person_named_in_the_line_doesnt_turn_down_photos_of_something_else(
    tmp_path: Path,
) -> None:
    # A line named a researcher and fossil bones; every bone was refused for not being the
    # researcher (2026-12-17).
    commons = FakeCommons(
        results={"dam power station": [commons_photo(1)], "copper winding": [commons_photo(5)]}
    )
    picker = station_then(PhotoPick(pick=0, why="Coils.", place_label=""))
    plan = hydro_plan(photo_search="copper winding", named_place_or_person="Ada Lovelace")
    run(tmp_path, commons, picker, plan=plan)
    assert "<must_be>\n\n</must_be>" in picker.calls[1][2]


# --- what no camera could film ------------------------------------------------------------

WATER_IN_THE_PIPE = "Falling water speeds up in the pipe."


def test_a_card_no_camera_could_film_gets_a_diagram_without_a_photo_search(tmp_path: Path) -> None:
    commons = stocked_commons()
    plan = hydro_plan(hidden_process=WATER_IN_THE_PIPE)
    station, pipe = run(
        tmp_path,
        commons,
        FakePicker([two_picks()[0]]),
        plan=plan,
        drawings=[drawing("first"), drawing("better")],
    )
    assert pipe.diagram == drawing("better")
    assert pipe.file is None and pipe.credit_line is None
    assert station.file == "station.jpg" and station.diagram is None
    assert commons.searches == ["dam power station"]
    # Retry draws and pays for nothing again.
    assert run(tmp_path, stocked_commons(), FakePicker([]), plan=plan) == [station, pipe]


def test_a_diagram_that_never_works_leaves_the_card_a_real_photo(tmp_path: Path) -> None:
    unsafe = [drawing(timeline="fetch(1);") for _ in range(3)]
    plan = hydro_plan(hidden_process=WATER_IN_THE_PIPE)
    _, pipe = run(tmp_path, stocked_commons(), FakePicker(two_picks()), plan=plan, drawings=unsafe)
    assert pipe.file == "pipe.jpg" and pipe.diagram is None
    _, again = run(tmp_path, stocked_commons(), FakePicker([]), plan=plan)
    assert again == pipe


def test_a_photo_saved_before_the_card_had_a_hidden_process_makes_way_for_a_diagram(
    tmp_path: Path,
) -> None:
    run(tmp_path, stocked_commons(), FakePicker(two_picks()))
    _, pipe = run(
        tmp_path,
        stocked_commons(),
        FakePicker([]),
        plan=hydro_plan(hidden_process=WATER_IN_THE_PIPE),
        drawings=[drawing("first"), drawing("better")],
    )
    assert pipe.diagram == drawing("better")
