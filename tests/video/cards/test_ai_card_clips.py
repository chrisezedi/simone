"""AI video clips for editorial-stack cards: which cards may have one, the prompt, the clip
length, and making them all at once with a check (one remake on a "no", a photo after that)."""

from dataclasses import dataclass, field
from pathlib import Path

import pytest

from simone.llm.errors import LLMCallError
from simone.pipeline.prompt_store import FetchedPrompt
from simone.video.cards.ai_card_clips import (
    CHECK_AI_CLIP_PROMPT_NAME,
    CHECK_AI_CLIP_STEP,
    AiClipCheck,
    ClipFrames,
    ClipRequest,
    MadeClip,
    NoClip,
    card_clip_prompt,
    clip_seconds_for,
    make_checked_ai_clips,
    why_no_ai_clip,
)
from simone.video.openrouter_media_client import ClipJobState, MediaCallError
from simone.video.video_cost_ledger import CostLedger
from simone.video.video_steps import VideoStepError
from tests.video.cards.test_ai_card_images import FakeChecker
from tests.video.cards.test_card_plan import make_card

LINE = "A cat purrs when it is relaxed and comfortable."


# --- which cards may have a clip -------------------------------------------------------------


def test_a_generic_subject_may_have_a_clip() -> None:
    card = make_card("sofa", [1], photo_search="cat relaxing on sofa", headline="Comfortable")
    assert why_no_ai_clip(card, [LINE]) is None


def test_a_named_place_may_not_have_a_clip() -> None:
    card = make_card("baarle", [1], named_place_or_person="Baarle-Nassau")
    assert why_no_ai_clip(card, []) is not None


def test_a_card_with_an_arrow_keeps_its_photo() -> None:
    card = make_card(
        "turbine",
        [1],
        photo_search="turbine blades",
        arrow_part="the blades",
        arrow_draw_word="blades",
    )
    assert why_no_ai_clip(card, ["Water spins the blades."]) == (
        "an arrow points at a part of its picture"
    )


# --- the prompt and the length ---------------------------------------------------------------


def test_the_clip_prompt_asks_for_generic_realistic_footage_without_names() -> None:
    prompt = card_clip_prompt("cat relaxing on sofa", ["In Baarle, a cat relaxes on the sofa."])
    assert prompt.startswith("Realistic cinematic footage of cat relaxing sofa")
    assert "Baarle" not in prompt
    for rule in ("no cuts", "no text", "no people's faces", "no maps", "slow, steady camera"):
        assert rule in prompt.lower()


@pytest.mark.parametrize(
    ("card_seconds", "clip_seconds"),
    [(2.0, 4), (4.0, 4), (5.0, 4), (5.5, 6), (7.5, 6), (8.0, 8), (14.0, 8)],
)
def test_the_clip_is_the_shortest_that_covers_the_card(
    card_seconds: float, clip_seconds: int
) -> None:
    assert clip_seconds_for(card_seconds) == clip_seconds


# --- making and checking ---------------------------------------------------------------------


@dataclass
class FakeClipMaker:
    """Each started clip is "working" for ``looks_until_done`` looks, then done (or failed when
    its number is in ``fails``)."""

    looks_until_done: int = 1
    fails: set[int] = field(default_factory=set)
    start_error: MediaCallError | None = None
    prompts: list[str] = field(default_factory=list)
    seconds: list[int] = field(default_factory=list)
    looks: dict[str, int] = field(default_factory=dict)

    def start_card_clip(self, prompt: str, *, model: str, seconds: int) -> str:
        if self.start_error is not None:
            raise self.start_error
        self.prompts.append(prompt)
        self.seconds.append(seconds)
        return f"job-{len(self.prompts)}"

    def card_clip_state(self, job_id: str) -> ClipJobState:
        self.looks[job_id] = self.looks.get(job_id, 0) + 1
        if self.looks[job_id] < self.looks_until_done:
            return ClipJobState("working")
        if int(job_id.removeprefix("job-")) in self.fails:
            return ClipJobState("failed", detail="failed: content policy")
        return ClipJobState("done", cost_usd=0.12)

    def download_card_clip(self, job_id: str) -> bytes:
        return f"mp4 of {job_id}".encode()


def fake_frames(clip_path: Path, seconds: float) -> ClipFrames:
    return ClipFrames(small_frames=[b"f1", b"f2", b"f3"], last_frame=b"last frame")


@dataclass
class Clock:
    now: float = 0.0

    def sleep(self, seconds: float) -> None:
        self.now += seconds


@dataclass
class Progress:
    lines: list[str] = field(default_factory=list)

    def picture_made(self, line: str) -> None:
        self.lines.append(line)


def check_prompt(name: str) -> FetchedPrompt:
    assert name == CHECK_AI_CLIP_PROMPT_NAME
    return FetchedPrompt(name=name, version=1, text="Check the clip.")


def yes(fit: bool = True) -> AiClipCheck:
    return AiClipCheck(fit_to_show=fit, why="A tabby cat on a sofa.")


def request(card_id: str = "sofa", seconds: float = 5.0) -> ClipRequest:
    return ClipRequest(
        card_id=card_id,
        file_stem=card_id,
        photo_search="cat relaxing on sofa",
        lines=[LINE],
        card_seconds=seconds,
    )


@dataclass
class Run:
    tmp_path: Path
    maker: FakeClipMaker = field(default_factory=FakeClipMaker)
    checker: FakeChecker = field(default_factory=FakeChecker)
    clock: Clock = field(default_factory=Clock)
    progress: Progress = field(default_factory=Progress)
    limit: float = 3.0
    stop: bool = False

    @property
    def ledger(self) -> CostLedger:
        return CostLedger(self.tmp_path / "cost-ledger.json")

    def go(self, *requests: ClipRequest) -> dict[str, MadeClip | NoClip]:
        self.tmp_path.mkdir(exist_ok=True)
        return make_checked_ai_clips(
            list(requests),
            maker=self.maker,
            checker=self.checker,
            take_frames=fake_frames,
            fetch_prompt=check_prompt,
            ledger=self.ledger,
            cost_limit_usd=self.limit,
            pictures_dir=self.tmp_path,
            progress=self.progress,
            should_stop=lambda: self.stop,
            sleep=self.clock.sleep,
            clock=lambda: self.clock.now,
        )


def test_every_clip_is_started_before_any_is_waited_for(tmp_path: Path) -> None:
    run = Run(tmp_path, maker=FakeClipMaker(looks_until_done=3))
    run.checker.answers = [yes(), yes()]
    made = run.go(request("sofa"), request("bowl"))
    assert made["sofa"] == MadeClip("sofa.mp4", "sofa.jpg", 4.0)
    assert made["bowl"] == MadeClip("bowl.mp4", "bowl.jpg", 4.0)
    # Both started at once, so the wait is three looks, not six.
    assert run.clock.now == pytest.approx(30.0)
    assert (tmp_path / "sofa.mp4").read_bytes() == b"mp4 of job-1"
    assert (tmp_path / "sofa.jpg").read_bytes() == b"last frame"
    assert not (tmp_path / "sofa.clip-job.json").exists()


def test_the_check_sees_three_frames_and_the_cost_goes_on_the_ledger(tmp_path: Path) -> None:
    run = Run(tmp_path)
    run.checker.answers = [yes()]
    run.go(request())
    assert run.checker.steps == [CHECK_AI_CLIP_STEP]
    assert len(run.checker.images[0]) == 3
    assert "<card_should_show>\ncat relaxing on sofa" in run.checker.requests[0]
    assert run.ledger.openrouter_usd() == pytest.approx(0.12)


def test_a_turned_down_clip_is_made_once_more(tmp_path: Path) -> None:
    run = Run(tmp_path)
    run.checker.answers = [yes(False), yes()]
    made = run.go(request())
    assert isinstance(made["sofa"], MadeClip)
    assert len(run.maker.prompts) == 2
    assert "didn't pass; making another" in " ".join(run.progress.lines)


def test_two_turned_down_clips_leave_the_card_to_the_photo_search(tmp_path: Path) -> None:
    run = Run(tmp_path)
    run.checker.answers = [yes(False), yes(False)]
    made = run.go(request())
    assert isinstance(made["sofa"], NoClip)
    assert not (tmp_path / "sofa.mp4").exists()


def test_a_clip_that_wasnt_made_leaves_the_card_to_the_photo_search(tmp_path: Path) -> None:
    run = Run(tmp_path, maker=FakeClipMaker(fails={1}))
    run.checker.answers = [yes()]
    made = run.go(request("sofa"), request("bowl"))
    assert made["sofa"] == NoClip("the clip wasn't made")
    assert isinstance(made["bowl"], MadeClip)


def test_a_clip_that_takes_too_long_is_given_up_on(tmp_path: Path) -> None:
    run = Run(tmp_path, maker=FakeClipMaker(looks_until_done=10_000))
    made = run.go(request())
    assert made["sofa"] == NoClip("the clip took too long to make")


def test_the_cost_limit_skips_clips_it_has_no_room_for(tmp_path: Path) -> None:
    # Room for one 6 s clip ($0.18) and its check (at most about $0.13), not a second clip.
    run = Run(tmp_path, limit=0.32)
    run.checker.answers = [yes()]
    made = run.go(request("sofa", seconds=7.0), request("bowl", seconds=7.0))
    assert isinstance(made["sofa"], MadeClip)
    assert made["bowl"] == NoClip(
        "the cost limit has no room for another clip", worth_trying_later=True
    )
    assert len(run.maker.prompts) == 1


def test_a_refused_key_fails_the_step(tmp_path: Path) -> None:
    run = Run(tmp_path, maker=FakeClipMaker(start_error=MediaCallError("auth", "no", 401)))
    with pytest.raises(VideoStepError):
        run.go(request())


@dataclass
class CreditRunsOutMaker(FakeClipMaker):
    """Starts ``room`` clips, then is out of credit."""

    room: int = 1

    def start_card_clip(self, prompt: str, *, model: str, seconds: int) -> str:
        if len(self.prompts) >= self.room:
            raise MediaCallError("credits", "out of credit", 402)
        return super().start_card_clip(prompt, model=model, seconds=seconds)


def test_running_out_of_credit_stops_the_clips_and_the_rest_get_photos(tmp_path: Path) -> None:
    run = Run(tmp_path, maker=CreditRunsOutMaker(room=1))
    run.checker.answers = [yes()]
    made = run.go(request("sofa"), request("bowl"), request("yarn"))
    assert isinstance(made["sofa"], MadeClip)
    assert made["bowl"] == NoClip("OpenRouter is out of credit for clips", worth_trying_later=True)
    assert made["yarn"] == NoClip("the clip budget is used up", worth_trying_later=True)


def test_a_check_opus_couldnt_make_leaves_the_card_to_the_photo_search(tmp_path: Path) -> None:
    run = Run(tmp_path)
    run.checker.answers = [LLMCallError(CHECK_AI_CLIP_STEP, "timeout", "slow")]
    assert run.go(request())["sofa"] == NoClip("the clip couldn't be checked")


def test_a_stop_while_waiting_keeps_the_job_so_retry_doesnt_pay_again(tmp_path: Path) -> None:
    run = Run(tmp_path, stop=True)
    assert run.go(request()) == {}
    assert (tmp_path / "sofa.clip-job.json").exists()
    # Retry: the saved job is waited for, not started again.
    again = Run(tmp_path)
    again.checker.answers = [yes()]
    made = again.go(request())
    assert isinstance(made["sofa"], MadeClip)
    assert again.maker.prompts == []


def test_clips_stop_at_the_clip_budget_so_photos_keep_room(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("simone.video.cards.ai_card_clips.AI_CLIP_MOST_USD_PER_RUN", 0.30)
    run = Run(tmp_path, limit=100.0)
    run.checker.answers = [yes(), yes()]
    made = run.go(request("sofa"), request("bowl"), request("yarn"))  # $0.12 each
    assert isinstance(made["sofa"], MadeClip) and isinstance(made["bowl"], MadeClip)
    assert made["yarn"] == NoClip("the clip budget is used up", worth_trying_later=True)
