"""The card video job end to end with every outside service faked: a full run saves the video
with its credits, each step reports its progress, a run that failed while finding pictures
resumes without paying again for what it kept, the cost limit and Stop end it plainly, no music
is ever mixed, a card with no photo becomes a text card with a note, a card naming a part gets
its arrow, words on a card the script doesn't say leave a note (kept on a resume), and a rerun
after a saved video starts fresh but keeps the voice."""

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import pytest
from pydantic import BaseModel

from agents.video.cards.ai_card_images import AiImageCheck
from agents.video.cards.arrow_placing import ArrowCheckAnswer, ArrowTipAnswer
from agents.video.cards.card_plan import CardPlan
from agents.video.cards.make_card_video_job import (
    STOPPED_REASON,
    CardVideoJobDeps,
    CardVideoTools,
    make_card_video,
)
from agents.video.cards.photo_picking import PhotoPick
from agents.video.frame_timing import saved_frame_timings
from agents.video.video_cost_ledger import CostLedger
from agents.video.video_outcome import VideoOutcome
from agents.video.video_steps import VideoStep
from agents.video.video_working_folder import VideoWorkingFolder
from agents.video.voice_transcript import SpokenWord, VoiceTranscript
from agents.video.wikimedia_client import CommonsFile
from core.config import VIDEO_CARD_PROMPT_NAMES, VIDEO_VOICE, VideoVoice
from core.costs import add_cost
from core.finished_video_store import LocalFolderVideoStore
from core.llm.client import StructuredResult
from core.llm.errors import LLMCallError, StepName
from core.prompt_store import (
    PROMPT_DIFFERS_REASON,
    FetchedPrompt,
    PromptDiffersFromRepositoryError,
)
from core.tracing import NoopVideoTracer
from tests.prompt_files import repo_prompt
from tests.video.cards.test_ai_card_images import FakeImageMaker
from tests.video.cards.test_arrow_placing import fake_crop, fake_mark
from tests.video.cards.test_card_plan import HYDRO_LINES, good_hydro_plan, make_script, with_card
from tests.video.cards.test_card_planning import USAGE
from tests.video.cards.test_diagram_drawing import drawing
from tests.video.cards.test_photo_picking import FakeCommons, commons_photo, fake_shrink
from tests.video.test_audio_mix import FakeMixer
from tests.video.test_media_checks import fake_probe

BRIEF_ID = "b_01HYDRO"
TOPIC = "How hydroelectric dams work"
BRIEF_TEXT = "Hoover Dam makes about 4 billion kilowatt hours a year."
SCRIPT = make_script(HYDRO_LINES)
SECONDS_PER_WORD = 0.4
SPOKEN_WORDS = [word for frame in SCRIPT.frames for word in frame.voiceover.split()]
VOICE_SECONDS = round(len(SPOKEN_WORDS) * SECONDS_PER_WORD + 0.5, 2)
PLAN_COST_USD = 0.08
PICK_COST_USD = 0.04
ARROW_CALL_COST_USD = 0.02
DRAWING_COST_USD = 0.17
# The good hydro plan's photo cards, in order, and what each searches Commons for.
PHOTO_SEARCHES = ["dam power station", "dam penstock pipe", "hydroelectric dam spillway"]


@dataclass
class FakeNarrator:
    texts: list[str] = field(default_factory=list)

    def speak(self, text: str, voice: VideoVoice) -> bytes:
        self.texts.append(text)
        add_cost("llm", 0.01)
        return f"AUDIO:{VOICE_SECONDS}".encode()


@dataclass
class FakeTranscriber:
    """Hears every script word, one every 0.4 s."""

    calls: int = 0

    def transcribe_words(self, audio: bytes, *, audio_format: str, model: str) -> VoiceTranscript:
        self.calls += 1
        add_cost("llm", 0.001)
        words = [
            SpokenWord(
                text=text,
                start=round(index * SECONDS_PER_WORD, 3),
                end=round((index + 1) * SECONDS_PER_WORD, 3),
            )
            for index, text in enumerate(SPOKEN_WORDS)
        ]
        return VoiceTranscript(words=words, cost_usd=0.001)


def pipe_tip() -> ArrowTipAnswer:
    return ArrowTipAnswer(part_is_visible=True, x=500, y=300, why="The pipe runs down here.")


def pipe_check() -> ArrowCheckAnswer:
    return ArrowCheckAnswer(square_is_on_the_part=True, why="The square is on the pipe.")


@dataclass
class FakeCardLlm:
    """Opus as the card job uses it: plans the cards (step ``video_plan_cards``), picks the
    photos (step ``video_pick_photo``) and places and checks the pipe card's arrow, each answer
    in turn. An ``LLMCallError`` in the picks is raised in place of that pick."""

    plans: list[CardPlan]
    picks: list[PhotoPick | LLMCallError]
    tips: list[ArrowTipAnswer] = field(default_factory=lambda: [pipe_tip()])
    checks: list[ArrowCheckAnswer] = field(default_factory=lambda: [pipe_check()])
    ai_image_checks: list[AiImageCheck] = field(default_factory=list)
    steps: list[StepName] = field(default_factory=list)
    pick_requests: list[str] = field(default_factory=list)
    drawing_error: LLMCallError | None = None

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
        if step == "video_plan_cards":
            add_cost("llm", PLAN_COST_USD)
            return StructuredResult(schema.model_validate(self.plans.pop(0).model_dump()), USAGE)
        if step == "video_draw_diagram":
            add_cost("llm", DRAWING_COST_USD)
            if self.drawing_error is not None:
                raise self.drawing_error
            return StructuredResult(schema.model_validate(drawing().model_dump()), USAGE)
        if step == "video_check_ai_image":
            add_cost("llm", ARROW_CALL_COST_USD)
            check = self.ai_image_checks.pop(0)
            return StructuredResult(schema.model_validate(check.model_dump()), USAGE)
        if step in ("video_place_arrow", "video_check_arrow"):
            add_cost("llm", ARROW_CALL_COST_USD)
            answer_of_arrow: ArrowTipAnswer | ArrowCheckAnswer = (
                self.tips.pop(0) if step == "video_place_arrow" else self.checks.pop(0)
            )
            return StructuredResult(schema.model_validate(answer_of_arrow.model_dump()), USAGE)
        add_cost("llm", PICK_COST_USD)
        self.pick_requests.append(user)
        answer = self.picks.pop(0)
        if isinstance(answer, LLMCallError):
            raise answer
        return StructuredResult(schema.model_validate(answer.model_dump()), USAGE)


@dataclass
class FakeRenderer:
    """Writes a fake video as long as the page says (``VIDEO:<seconds>``), or ``seconds_off``
    seconds longer."""

    pages: list[str] = field(default_factory=list)
    seconds_off: float = 0.0
    on_render: Callable[[], None] = lambda: None

    def render(self, project_dir: Path, output_path: Path, should_stop: object) -> None:
        self.on_render()
        page = (project_dir / "index.html").read_text()
        self.pages.append(page)
        found = re.search(r'id="root"[^>]*data-duration="([^"]+)"', page)
        assert found is not None
        output_path.write_bytes(f"VIDEO:{float(found.group(1)) + self.seconds_off}".encode())


@dataclass
class FakePrompts:
    differing_name: str | None = None  # this prompt wasn't uploaded
    versions_and_texts: dict[str, tuple[int, str]] = field(default_factory=dict)  # overrides
    asked: list[str] = field(default_factory=list)

    def get(self, name: str) -> FetchedPrompt:
        self.asked.append(name)
        if name == self.differing_name:
            raise PromptDiffersFromRepositoryError(name)
        version, text = self.versions_and_texts.get(name, (1, f"The {name} prompt."))
        return FetchedPrompt(name=name, version=version, text=text)


@dataclass
class RecordedProgress:
    events: list[str] = field(default_factory=list)

    def step_started(self, step: VideoStep) -> None:
        self.events.append(f"started {step}")

    def step_skipped(self, step: VideoStep) -> None:
        self.events.append(f"skipped {step}")

    def picture_made(self, line: str) -> None:
        self.events.append(f"picture: {line}")


def stocked_commons() -> FakeCommons:
    """A different fitting photo for each photo card's search."""
    results: dict[str, list[CommonsFile]] = {
        search: [commons_photo(number)] for number, search in enumerate(PHOTO_SEARCHES, start=1)
    }
    return FakeCommons(results=results)


def three_picks() -> list[PhotoPick | LLMCallError]:
    return [
        PhotoPick(pick=0, why="The station.", place_label="Hoover Dam, Nevada"),
        PhotoPick(pick=0, why="The pipe.", place_label=""),
        PhotoPick(pick=0, why="The spillway.", place_label=""),
    ]


@dataclass
class Setup:
    tmp_path: Path
    narrator: FakeNarrator = field(default_factory=FakeNarrator)
    prompts: FakePrompts = field(default_factory=FakePrompts)
    transcriber: FakeTranscriber = field(default_factory=FakeTranscriber)
    llm: FakeCardLlm = field(
        default_factory=lambda: FakeCardLlm(plans=[good_hydro_plan()], picks=three_picks())
    )
    commons: FakeCommons = field(default_factory=stocked_commons)
    image_maker: FakeImageMaker = field(default_factory=FakeImageMaker)
    renderer: FakeRenderer = field(default_factory=FakeRenderer)
    mixer: FakeMixer = field(default_factory=FakeMixer)
    cost_limit_usd: float = 3.0
    attempt_time_limit_seconds: float = 60 * 60

    def deps(self) -> CardVideoJobDeps:
        return CardVideoJobDeps(
            tools=CardVideoTools(
                narrator=self.narrator,
                transcriber=self.transcriber,
                llm=self.llm,
                prompts=self.prompts,
                renderer=self.renderer,
                audio_mixer=self.mixer,
                probe=fake_probe,
                commons=self.commons,
                image_maker=self.image_maker,
                shrink=fake_shrink,
                crop_to_card_view=fake_crop,
                mark_the_tip=fake_mark,
                sleep=lambda seconds: None,
                take_diagram_frames=lambda video_path, seconds: [b"jpeg" for _ in seconds],
            ),
            tracer=NoopVideoTracer(),
            voice=VIDEO_VOICE,
            video_store=LocalFolderVideoStore(self.tmp_path / "Simone Videos"),
            video_work_dir=self.tmp_path / "work",
            cost_limit_usd=self.cost_limit_usd,
            today=lambda: date(2026, 12, 9),
            attempt_time_limit_seconds=self.attempt_time_limit_seconds,
        )

    def run(
        self,
        progress: RecordedProgress | None = None,
        should_stop: Callable[[], bool] = lambda: False,
    ) -> VideoOutcome:
        return make_card_video(
            brief_id=BRIEF_ID,
            topic=TOPIC,
            script=SCRIPT,
            brief_text=BRIEF_TEXT,
            deps=self.deps(),
            progress=progress,
            should_stop=should_stop,
        )

    @property
    def work_dir(self) -> Path:
        return self.tmp_path / "work" / "editorial" / BRIEF_ID


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    return Setup(tmp_path=tmp_path)


# --- a full run -----------------------------------------------------------------------------


def test_a_full_run_saves_the_video_and_its_credits(setup: Setup) -> None:
    outcome = setup.run()
    assert outcome.status == "ready", outcome.reason
    folder = setup.tmp_path / "Simone Videos" / f"2026-12-09 {TOPIC}"
    assert outcome.video_path == folder / f"{TOPIC}.mp4"
    assert outcome.video_path.read_bytes().startswith(b"VIDEO:")
    assert outcome.file_bytes == outcome.video_path.stat().st_size
    assert outcome.credits_path == folder / "credits.txt"
    credits_text = outcome.credits_path.read_text()
    assert "Hoover Dam, Nevada · Photo: Jane Smith · CC BY 4.0" in credits_text
    assert "https://commons.wikimedia.org/wiki/File:Dam_1.jpg" in credits_text
    assert "https://creativecommons.org/licenses/by/4.0" in credits_text
    assert f"Voice: AI narration ({VIDEO_VOICE.name_in_credits})." in credits_text
    assert "Music" not in credits_text
    assert (setup.work_dir / "card-plan.json").is_file()
    assert (setup.work_dir / "cost-ledger.json").is_file()


def test_a_saved_video_leaves_no_second_copy_in_the_working_folder(setup: Setup) -> None:
    # The library holds the video; the working folder keeps only what a re-make reuses.
    outcome = setup.run()
    assert outcome.status == "ready", outcome.reason
    assert not (setup.work_dir / "render").exists()
    assert not (setup.work_dir / "mixed-audio.wav").exists()
    assert (setup.work_dir / "voice.mp3").is_file()


def test_a_video_that_could_not_be_saved_keeps_its_render_for_retry(setup: Setup) -> None:
    (setup.tmp_path / "Simone Videos").write_text("a file where the library should be")
    outcome = setup.run()
    assert outcome.failed_step == "saving"
    assert (setup.work_dir / "render" / "video.mp4").is_file()


def test_the_outcome_carries_the_credits_as_data_and_the_cost_split(setup: Setup) -> None:
    outcome = setup.run()
    assert [entry["kind"] for entry in outcome.credits] == [
        "commons_photo",
        "commons_photo",
        "commons_photo",
        "voice",
    ]
    station = outcome.credits[0]
    assert station == {
        "kind": "commons_photo",
        "subject": "Power station",
        "media": "photo",
        "title": station["title"],
        "creator": "Jane Smith",
        "licence": "CC BY 4.0",
        "licence_url": "https://creativecommons.org/licenses/by/4.0",
        "source_page": "https://commons.wikimedia.org/wiki/File:Dam_1.jpg",
    }
    assert outcome.credits[-1] == {
        "kind": "voice",
        "text": f"AI narration ({VIDEO_VOICE.name_in_credits})",
    }
    assert outcome.anthropic_usd == pytest.approx(
        PLAN_COST_USD + 3 * PICK_COST_USD + 2 * ARROW_CALL_COST_USD
    )
    assert outcome.openrouter_usd == pytest.approx(0.011)
    assert outcome.part_names == ()


def test_every_step_reports_its_progress_in_order(setup: Setup) -> None:
    progress = RecordedProgress()
    assert setup.run(progress).status == "ready"
    assert progress.events == [
        "started voicing",
        "started timing",
        "started planning",
        "started making_pictures",
        "picture: Found a photo of dam power station on Commons",
        "picture: Found a photo of dam penstock pipe on Commons",
        "picture: Found a photo of hydroelectric dam spillway on Commons",
        "picture: An arrow points at the pipe",
        "started checking",
        "started rendering",
        "started saving",
    ]


def test_the_planner_picker_and_arrow_calls_run_in_order(setup: Setup) -> None:
    setup.run()
    assert setup.llm.steps == [
        "video_plan_cards",
        *["video_pick_photo"] * 3,
        "video_place_arrow",
        "video_check_arrow",
    ]


# --- arrows ---------------------------------------------------------------------------------


def test_the_card_naming_a_part_gets_its_arrow_on_the_page(setup: Setup) -> None:
    assert setup.run().status == "ready"
    page = setup.renderer.pages[0]
    assert page.count("<svg") == 1
    assert 'id="arrow-shaft-1"' in page  # the pipe is the plan's second card
    assert '#pile-card-1 .photo > *", {scale: 1.0, transformOrigin: "54% 47%"}' in page
    assert (setup.work_dir / "arrows" / "pipe.json").is_file()


def test_an_arrow_the_check_turns_down_isnt_drawn(setup: Setup) -> None:
    setup.llm.checks = [
        ArrowCheckAnswer(square_is_on_the_part=False, why="The square is on the sky.")
    ]
    outcome = setup.run()
    assert outcome.status == "ready", outcome.reason
    assert "<svg" not in setup.renderer.pages[0]


def test_a_rerender_reuses_the_saved_arrow(setup: Setup) -> None:
    setup.renderer.seconds_off = 5.0
    assert setup.run().failed_step == "rendering"
    setup.renderer.seconds_off = 0.0
    setup.llm.steps.clear()
    assert setup.run().status == "ready"
    assert setup.llm.steps == []
    assert 'id="arrow-shaft-1"' in setup.renderer.pages[-1]


def test_the_page_shows_the_photos_and_runs_three_seconds_past_the_voice(setup: Setup) -> None:
    outcome = setup.run()
    page = setup.renderer.pages[0]
    assert "photos/station.jpg" in page and "photos/never.jpg" in page
    assert outcome.video_path is not None
    seconds = float(outcome.video_path.read_text().removeprefix("VIDEO:"))
    timings = saved_frame_timings(VideoWorkingFolder(setup.work_dir), len(SCRIPT.frames))
    assert timings is not None
    assert seconds == pytest.approx(timings.total_seconds + 3.0)


# --- sound ----------------------------------------------------------------------------------


def test_no_music_is_ever_mixed(setup: Setup) -> None:
    outcome = setup.run()
    assert setup.mixer.calls == [None]
    assert not any("music" in note.lower() for note in outcome.notes)
    assert "Loudness: -14.0 LUFS, true peak -1.0 dBTP" in outcome.notes


# --- a card with no photo -------------------------------------------------------------------


def test_a_card_with_no_fitting_photo_gets_a_checked_ai_image_and_no_arrow(setup: Setup) -> None:
    del setup.commons.results["dam penstock pipe"]
    setup.llm.picks = [three_picks()[0], three_picks()[2]]
    setup.llm.ai_image_checks = [AiImageCheck(fit_to_show=True, why="A steep pipe.")]
    outcome = setup.run()
    assert outcome.status == "ready", outcome.reason
    assert "video_check_ai_image" in setup.llm.steps
    # The pipe card names a part, but an AI image never gets an arrow.
    assert "video_place_arrow" not in setup.llm.steps
    assert "photos/pipe.png" in setup.renderer.pages[0]
    ai_entries = [entry for entry in outcome.credits if entry["kind"] == "ai_picture"]
    assert ai_entries == [
        {"kind": "ai_picture", "subject": "Steep pipe", "version": None, "model": "Seedream 5.5"}
    ]
    assert outcome.video_path is not None
    credits_text = (outcome.video_path.parent / "credits.txt").read_text()
    assert "Steep pipe · AI image (Seedream 5.5)" in credits_text


def test_a_card_with_no_fitting_photo_is_a_text_card_with_a_note(setup: Setup) -> None:
    del setup.commons.results["dam penstock pipe"]
    setup.llm.picks = [three_picks()[0], three_picks()[2]]
    setup.llm.ai_image_checks = [AiImageCheck(fit_to_show=False, why="Text on it.")] * 2
    outcome = setup.run()
    assert outcome.status == "ready", outcome.reason
    assert (
        "No fitting free photo of dam penstock pipe, and the AI images didn't pass the check; "
        "shown with another card's photo"
    ) in outcome.notes
    assert "photos/pipe.jpg" not in setup.renderer.pages[0]
    assert [entry.get("subject") for entry in outcome.credits[:-1]] == [
        "Power station",
        "Power never stops",
    ]


def test_two_cards_never_show_the_same_commons_photo(setup: Setup) -> None:
    same = [commons_photo(1), commons_photo(2), commons_photo(3)]
    setup.commons.results = dict.fromkeys(PHOTO_SEARCHES, same)
    outcome = setup.run()
    assert outcome.status == "ready", outcome.reason
    shown = [entry["source_page"] for entry in outcome.credits if entry["kind"] == "commons_photo"]
    assert len(set(shown)) == 3


# --- failures and resuming ------------------------------------------------------------------


def no_credit() -> LLMCallError:
    return LLMCallError("video_pick_photo", "credits", "out of credit", 402)


def test_a_resume_after_finding_pictures_failed_keeps_the_saved_cards(setup: Setup) -> None:
    setup.llm.picks = [three_picks()[0], no_credit()]
    first = setup.run()
    assert (first.status, first.failed_step) == ("failed", "making_pictures")
    assert first.reason == "Couldn't pick photos: OpenRouter refused the key or is out of credit"

    setup.commons.searches.clear()
    setup.llm.steps.clear()
    setup.llm.picks = three_picks()[1:]
    progress = RecordedProgress()
    second = setup.run(progress)
    assert second.status == "ready", second.reason
    assert progress.events[:4] == [
        "skipped voicing",
        "skipped timing",
        "skipped planning",
        "started making_pictures",
    ]
    assert setup.commons.searches == PHOTO_SEARCHES[1:]  # the station card was kept
    assert setup.llm.steps == [
        "video_pick_photo",
        "video_pick_photo",
        "video_place_arrow",
        "video_check_arrow",
    ]
    assert len(setup.narrator.texts) == 1
    # The refused pick was paid for too (a failed call goes on the ledger as OpenRouter's).
    assert second.total_usd == pytest.approx(
        0.011 + PLAN_COST_USD + 4 * PICK_COST_USD + 2 * ARROW_CALL_COST_USD
    )


@dataclass
class CommonsDownAfterOneSearch(FakeCommons):
    """Answers the first search, then doesn't answer at all."""

    def photos_of(self, search_words: str, limit: int = 50) -> list[CommonsFile]:
        if self.searches:
            self.unavailable = True
        return super().photos_of(search_words, limit)


def test_commons_going_down_fails_the_video_and_retry_carries_on(setup: Setup) -> None:
    # An outage never gives a "ready" video of text cards: a ready video can't be retried.
    setup.commons = CommonsDownAfterOneSearch(results=stocked_commons().results)
    first = setup.run()
    assert (first.status, first.failed_step) == ("failed", "making_pictures")
    assert first.reason == "Wikimedia Commons didn't answer; press Retry to carry on"
    assert (setup.work_dir / "pictures" / "station.json").is_file()

    setup.commons = stocked_commons()
    setup.llm.picks = three_picks()[1:]
    second = setup.run()
    assert second.status == "ready", second.reason
    assert setup.commons.searches == PHOTO_SEARCHES[1:]  # the station card was kept
    assert not any("text card" in note for note in second.notes)


def test_a_pick_opus_couldnt_make_fails_the_video_with_its_reason(setup: Setup) -> None:
    setup.llm.picks = [
        three_picks()[0],
        LLMCallError("video_pick_photo", "timeout", "timed out", None),
    ]
    outcome = setup.run()
    assert (outcome.status, outcome.failed_step) == ("failed", "making_pictures")
    assert outcome.reason is not None
    assert outcome.reason.startswith("Couldn't pick a photo (")
    assert outcome.reason.endswith("); press Retry to carry on")


def test_the_cost_limit_fails_the_step_it_was_reached_at(setup: Setup) -> None:
    setup.cost_limit_usd = 0.05
    outcome = setup.run()
    assert (outcome.status, outcome.failed_step) == ("failed", "planning")
    assert outcome.reason is not None and outcome.reason.startswith("Cost limit reached")
    assert setup.llm.steps == []


def test_stop_ends_the_run_with_the_stopped_reason(setup: Setup) -> None:
    outcome = setup.run(should_stop=lambda: True)
    assert (outcome.status, outcome.reason, outcome.failed_step) == (
        "failed",
        STOPPED_REASON,
        "voicing",
    )
    assert setup.narrator.texts == []


def test_running_out_of_time_names_the_step(setup: Setup) -> None:
    setup.attempt_time_limit_seconds = -1.0
    outcome = setup.run()
    assert outcome.reason == "Took too long at Voicing"


def test_a_render_of_the_wrong_length_fails_rendering(setup: Setup) -> None:
    setup.renderer.seconds_off = 5.0
    outcome = setup.run()
    assert (outcome.status, outcome.failed_step) == ("failed", "rendering")
    assert outcome.reason is not None and outcome.reason.startswith("Couldn't render: the video")


def test_a_failed_render_is_retried_without_planning_or_picking_again(setup: Setup) -> None:
    setup.renderer.seconds_off = 5.0
    assert setup.run().failed_step == "rendering"
    setup.renderer.seconds_off = 0.0
    setup.llm.steps.clear()
    progress = RecordedProgress()
    outcome = setup.run(progress)
    assert outcome.status == "ready", outcome.reason
    assert setup.llm.steps == []
    assert "skipped checking" in progress.events
    assert "started rendering" in progress.events


# --- prompts ---------------------------------------------------------------------------------


def test_every_video_prompt_is_fetched_once_and_has_a_file(setup: Setup) -> None:
    assert setup.run().status == "ready"
    assert setup.prompts.asked == list(VIDEO_CARD_PROMPT_NAMES)
    assert len(VIDEO_CARD_PROMPT_NAMES) == 9
    for name in VIDEO_CARD_PROMPT_NAMES:
        assert repo_prompt(name)


@pytest.mark.parametrize("differing_name", VIDEO_CARD_PROMPT_NAMES)
def test_one_prompt_not_uploaded_stops_the_video_before_anything_is_paid_for(
    setup: Setup, differing_name: str
) -> None:
    setup.prompts.differing_name = differing_name
    progress = RecordedProgress()
    outcome = setup.run(progress)
    assert (outcome.status, outcome.failed_step) == ("failed", "voicing")
    assert outcome.reason == PROMPT_DIFFERS_REASON
    assert progress.events == []
    assert setup.narrator.texts == []
    assert setup.llm.steps == []
    assert outcome.total_usd == 0


def fail_at_rendering_then_allow_a_resume(setup: Setup) -> RecordedProgress:
    """A first run that fails at rendering, so the next run resumes with the plan's mark."""
    setup.renderer.seconds_off = 5.0
    assert setup.run().failed_step == "rendering"
    setup.renderer.seconds_off = 0.0
    return RecordedProgress()


def test_a_saved_plan_is_reused_when_the_prompt_has_a_new_number_but_the_same_text(
    setup: Setup,
) -> None:
    progress = fail_at_rendering_then_allow_a_resume(setup)
    setup.prompts.versions_and_texts = {"video/plan_cards": (7, "The video/plan_cards prompt.")}
    assert setup.run(progress).status == "ready"
    assert "skipped planning" in progress.events


def test_an_edited_plan_prompt_plans_the_cards_again(setup: Setup) -> None:
    progress = fail_at_rendering_then_allow_a_resume(setup)
    setup.prompts.versions_and_texts = {"video/plan_cards": (1, "An edited prompt.")}
    setup.llm.plans = [good_hydro_plan()]
    setup.run(progress)
    assert "started planning" in progress.events


# --- plan repairs ---------------------------------------------------------------------------


def test_a_plan_repaired_in_code_leaves_a_note_kept_on_a_resume(setup: Setup) -> None:
    made_up_title = good_hydro_plan(title="SOLAR FARMS")
    setup.llm.plans = [made_up_title, made_up_title]
    setup.renderer.seconds_off = 5.0
    assert setup.run().failed_step == "rendering"
    setup.renderer.seconds_off = 0.0
    setup.llm.steps.clear()
    progress = RecordedProgress()
    outcome = setup.run(progress)
    assert outcome.status == "ready", outcome.reason
    assert "skipped planning" in progress.events
    [note] = [note for note in outcome.notes if note.startswith("The card plan was repaired: ")]
    assert "SOLAR FARMS" in note
    assert "HOW HYDROELECTRIC DAMS WORK" in setup.renderer.pages[0]


def test_a_plan_saved_before_repair_notes_is_still_reused(setup: Setup) -> None:
    assert setup.run().status == "ready"
    plan_path = setup.work_dir / "card-plan.json"
    saved = json.loads(plan_path.read_text())
    plan_path.write_text(json.dumps(saved["plan"]))  # as the code before notes wrote it
    (setup.work_dir / "finished.json").unlink()
    setup.llm.steps.clear()
    progress = RecordedProgress()
    outcome = setup.run(progress)
    assert outcome.status == "ready", outcome.reason
    assert "skipped planning" in progress.events
    assert "video_plan_cards" not in setup.llm.steps


# --- the on-screen fact check ---------------------------------------------------------------

# The first card's headline: both words are in its line, so the plan's own rules pass, but not
# next to each other ("Every dam hides a power station"), so the fact check leaves a note.
NOT_SAID_NOTE = 'Card 1 headline "dam power" isn\'t said in the script or the brief'


def plan_with_a_headline_not_said() -> CardPlan:
    return with_card(good_hydro_plan(), 0, headline="dam power")


def test_the_good_plan_leaves_no_fact_check_notes(setup: Setup) -> None:
    outcome = setup.run()
    assert outcome.status == "ready", outcome.reason
    assert not any("isn't said in the script" in note for note in outcome.notes)


def test_words_on_a_card_not_said_leave_a_note_but_the_video_is_made(setup: Setup) -> None:
    setup.llm.plans = [plan_with_a_headline_not_said()]
    outcome = setup.run()
    assert outcome.status == "ready", outcome.reason
    assert NOT_SAID_NOTE in outcome.notes


def test_the_fact_check_notes_are_kept_when_a_resume_skips_checking(setup: Setup) -> None:
    setup.llm.plans = [plan_with_a_headline_not_said()]
    setup.renderer.seconds_off = 5.0
    assert setup.run().failed_step == "rendering"
    setup.renderer.seconds_off = 0.0
    progress = RecordedProgress()
    outcome = setup.run(progress)
    assert outcome.status == "ready", outcome.reason
    assert "skipped checking" in progress.events
    assert NOT_SAID_NOTE in outcome.notes


def test_a_check_saved_before_notes_were_kept_is_run_again(setup: Setup) -> None:
    """A working folder from before this check has an empty check file; it is checked again
    rather than read as no notes."""
    setup.llm.plans = [plan_with_a_headline_not_said()]
    setup.renderer.seconds_off = 5.0
    assert setup.run().failed_step == "rendering"
    (setup.work_dir / "card-plan-checked.json").write_text("")
    setup.renderer.seconds_off = 0.0
    progress = RecordedProgress()
    outcome = setup.run(progress)
    assert outcome.status == "ready", outcome.reason
    assert "started checking" in progress.events
    assert NOT_SAID_NOTE in outcome.notes


def test_a_rerun_after_a_saved_video_starts_fresh_but_keeps_the_voice(setup: Setup) -> None:
    assert setup.run().status == "ready"
    setup.llm.plans.append(good_hydro_plan())
    setup.llm.picks = three_picks()
    setup.llm.tips, setup.llm.checks = [pipe_tip()], [pipe_check()]
    setup.commons.searches.clear()
    progress = RecordedProgress()
    second = setup.run(progress)
    assert second.status == "ready", second.reason
    assert len(setup.narrator.texts) == 1
    assert progress.events[:3] == ["skipped voicing", "skipped timing", "started planning"]
    assert setup.commons.searches == PHOTO_SEARCHES  # the pictures are found again
    assert second.run_openrouter_usd == pytest.approx(0.0)
    # The arrow is placed again too: the arrows folder went with the pictures.
    assert second.anthropic_usd == pytest.approx(
        PLAN_COST_USD + 3 * PICK_COST_USD + 2 * ARROW_CALL_COST_USD
    )
    assert second.video_path is not None and second.video_path.parent.name.endswith("(2)")


# --- animated diagrams ------------------------------------------------------------------------


def explain_the_first_photo_card(setup: Setup) -> int:
    """Plan the first photo card as one no camera could film; its place in the plan."""
    plan = good_hydro_plan()
    station = next(i for i, card in enumerate(plan.cards) if card.kind == "photo")
    plan = with_card(
        plan, station, hidden_process="Water spins a wheel.",
        arrow_part=None, arrow_draw_word=None, key=False,
    )  # fmt: skip
    setup.llm = FakeCardLlm(plans=[plan], picks=three_picks()[1:])
    return station


def test_a_hidden_process_is_drawn_and_shown_on_the_page(setup: Setup) -> None:
    station = explain_the_first_photo_card(setup)
    assert setup.run().status == "ready"
    assert setup.llm.steps.count("video_draw_diagram") == 2  # drawn, then looked at and fixed
    assert f'drawDiagram("diagram-{station}", ' in setup.renderer.pages[-1]
    ledger = CostLedger(setup.work_dir / "cost-ledger.json")
    assert ledger.anthropic_usd() >= 2 * DRAWING_COST_USD


def test_a_diagram_that_couldnt_be_drawn_leaves_a_note(setup: Setup) -> None:
    explain_the_first_photo_card(setup)
    setup.llm.picks = three_picks()
    setup.llm.drawing_error = LLMCallError("video_draw_diagram", "timeout", "slow")
    outcome = setup.run()
    assert outcome.status == "ready", outcome.reason
    assert any("No diagram could be drawn" in note for note in outcome.notes)


def test_a_failed_render_keeps_the_diagrams_already_paid_for(setup: Setup) -> None:
    explain_the_first_photo_card(setup)
    setup.renderer.seconds_off = 5.0
    assert setup.run().failed_step == "rendering"
    setup.renderer.seconds_off = 0.0
    setup.llm.steps.clear()
    outcome = setup.run()
    assert outcome.status == "ready", outcome.reason
    assert setup.llm.steps == []
    assert [entry["kind"] for entry in outcome.credits] == ["commons_photo"] * 2 + ["voice"]
