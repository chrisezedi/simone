"""The card video job: turn one board script into an editorial-stack video, step by step.

Where it sits: the board's Make video button queues the brief -> ``board_video_job`` runs **this
job** -> the video is saved in the video library (``core.finished_video_store``).

Before any step, every video prompt is fetched (and, with Langfuse, checked against the
repository's files), and those texts are used for the whole job.

The seven steps, in order (``card_steps``; the board shows "Step N of 7"):
1. **voicing**: the narrator reads the script (reused when a checked voice is saved);
2. **timing**: the voice's words are heard and timed, so captions and cards land on their
   words. A rough timing is tried once more with a fresh hearing; still rough, the video fails;
3. **planning** ("Planning cards"): Opus writes the card plan (``card_planning``); a plan code
   had to repair leaves a note, saved with the plan so a resume still reports it;
4. **making_pictures** ("Finding pictures"): an animated diagram, drawn by Opus, for each card
   that explains something no camera could film (``diagram_drawing``). Then a real clip or a
   Commons photo for each other photo card (and for one whose diagram didn't work, with a note),
   picked by Opus, with a simpler search when the first finds nothing (``card_pictures``). A card
   with neither gets an AI clip or image checked by Opus, unless it shows a named person
   or place (or a likely name), or a border or map; a card with neither is shown as a text
   card, with a note. Commons, a pick or an AI image not answering fails the step with a plain
   reason ("...; press Retry to carry on"): the cards already found stay saved, so Retry
   carries on, and a passing outage never ends in a "ready" video short of pictures.
   Then each photo card with a real photo whose line names a part gets an arrow tip, placed and
   checked by Opus (``arrow_placing``); a card the check turns down has no arrow;
5. **checking**: the plan's free rules are checked once more, then the on-screen fact check
   (``on_screen_facts``): each card's shown words (headline and sub-line, or a number card's
   number with its unit) must be said, in order, in the script or the brief. A card that isn't
   leaves a note; it never fails the video. The notes are saved with the check, so a resume
   that skips checking still reports them;
6. **rendering**: the voice is mixed alone at platform loudness (no music), the page is built
   from the fixed template (``card_page``) and HyperFrames renders it; the video's length is
   then checked;
7. **saving**: the video and its credits go to the video library; the working folder's render
   and mixed audio are then removed, so the video is kept once.

**Running it again continues where the last run stopped.** Each saved result carries a mark of
what it was made from (``resume_marks``), and a step reuses it only while that still fits: the
voice and timing while the script is unchanged; the plan while the script, its timing and the
plan prompt's text are; the check while the plan, script and brief are; the render while the plan,
pictures, arrows and voice are.
Pictures and arrows are saved one card at a time, so finding pictures always runs and skips the
cards already found.
Saving always runs. After a saved video, the next run starts fresh from the plan.

**Cost:** every paid call goes into ``cost-ledger.json``, numbered by run and kept across runs.
Each run may spend ``cost_limit_usd`` on top of what earlier runs spent, and no paid call is
made that could take it past that. **Time:** a run gives up after
``attempt_time_limit_seconds`` (an hour) with "Took too long at <step>".

The working folder, ``<video_work_dir>/editorial/<brief id>/``, is kept so it can be looked at
(without the render and mixed audio once the video is saved).
"""

import json
import logging
import shutil
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ValidationError

from agents.scriptwriter.script_form import ScriptForm
from agents.video.audio_mix import (
    AudioMixer,
    AudioMixRecord,
    audio_mix_notes,
    mix_the_voice_alone,
)
from agents.video.cards.ai_card_clips import CardClipMaker, ClipFrameTaker, take_clip_frames
from agents.video.cards.ai_card_images import CardImageMaker
from agents.video.cards.arrow_placing import (
    ArrowPlacingTools,
    CardArrow,
    CardViewCropper,
    TipMarker,
    crop_to_card_view,
    mark_the_tip,
    place_card_arrows,
)
from agents.video.cards.card_credits import (
    card_credit_entries,
    card_credits_text,
)
from agents.video.cards.card_page import (
    ArrowTip,
    CardPhoto,
    build_card_project,
    card_video_seconds,
)
from agents.video.cards.card_pictures import CardPicture, CardPictureTools, find_card_pictures
from agents.video.cards.card_plan import (
    CardPlan,
    CardTime,
    card_times,
    find_card_plan_problems,
)
from agents.video.cards.card_planning import (
    PLAN_CARDS_PROMPT_NAME,
    CardPlanAndNotes,
    plan_the_cards,
)
from agents.video.cards.card_steps import CARD_STEP_LABELS
from agents.video.cards.diagram_drawing import (
    DiagramFrameTaker,
    SpokenWord,
    take_diagram_frames,
)
from agents.video.cards.diagram_page import DiagramDrawing
from agents.video.cards.photo_picking import (
    PICK_PHOTO_PROMPT_NAME,
    CardPhotoLibrary,
    PhotoPicker,
    PhotoShrinker,
    shrink_to_candidate_width,
)
from agents.video.cards.real_clip_sources import RealClipSource
from agents.video.film_frames import frames_to_film, narration_of
from agents.video.frame_timing import FrameTimings, saved_frame_timings, time_the_frames
from agents.video.hyperframes_render import VideoRenderer
from agents.video.media_checks import ProbedMedia, video_problem
from agents.video.on_screen_facts import OnScreenText, find_on_screen_fact_problems
from agents.video.resume_marks import fingerprint_of, has_mark, remove_mark, save_mark
from agents.video.video_cost_ledger import CostLedger, CostLimitReachedError
from agents.video.video_outcome import VideoOutcome
from agents.video.video_steps import VideoStep, VideoStepError, VideoStoppedError
from agents.video.video_working_folder import (
    VideoWorkingFolder,
    move_into_place,
    partial_path_for,
    save_text_in_one_piece,
)
from agents.video.voicing import Narrator, saved_voice_seconds, voice_the_script
from agents.video.word_timing import VoiceTranscriber, WordAlignment, saved_word_alignment
from core.config import VIDEO_ATTEMPT_TIME_LIMIT_SECONDS, VIDEO_CARD_PROMPT_NAMES, VideoVoice
from core.costs import metered
from core.finished_video_store import FinishedVideoStore, SavedVideo
from core.prompt_store import (
    FetchedPrompt,
    PromptSource,
    PromptUnavailableError,
    reason_for_the_card,
)
from core.tracing import RunSpan, VideoTracer

__all__ = [
    "CARD_FOLDER_NAME",
    "CARD_TRACE_NAME",
    "STOPPED_REASON",
    "CardVideoJobDeps",
    "CardVideoProgress",
    "CardVideoTools",
    "make_card_video",
]

logger = logging.getLogger(__name__)

CARD_TRACE_NAME = "simone-make-card-video"
CARD_FOLDER_NAME = "editorial"  # the working folder: <video_work_dir>/editorial/<brief id>
STOPPED_REASON = "Stopped before it finished"
WENT_WRONG_REASON = "Something went wrong"
# The render wrapper's time-out ("Couldn't render: it took longer than 15 minutes").
RENDER_TOO_SLOW_START = "Couldn't render: it took longer than "
PROBLEMS_SHOWN_IN_THE_FAILURE = 3


@dataclass(frozen=True)
class CardVideoTools:
    """The outside services and programs the steps use. Tests pass fakes."""

    narrator: Narrator
    transcriber: VoiceTranscriber
    # The structured LLM client pinned to Opus: it plans the cards, picks the photos, checks the
    # AI images and places the arrows (all but the planning call send images).
    llm: PhotoPicker
    prompts: PromptSource
    renderer: VideoRenderer
    audio_mixer: AudioMixer
    probe: Callable[[Path], ProbedMedia | None]  # media_checks.probe_media
    commons: CardPhotoLibrary  # ExaFirstPhotoLibrary
    image_maker: CardImageMaker  # OpenRouterMediaClient: AI images for cards with no photo
    shrink: PhotoShrinker = shrink_to_candidate_width  # ffmpeg; tests pass a fake
    crop_to_card_view: CardViewCropper = crop_to_card_view  # ffmpeg; tests pass a fake
    mark_the_tip: TipMarker = mark_the_tip  # ffmpeg; tests pass a fake
    photo_search_usd: float = 0.0  # the most one photo search can cost
    # OpenRouterMediaClient: AI video clips, for cards with no real photo; None makes none.
    clip_maker: CardClipMaker | None = None
    take_clip_frames: ClipFrameTaker = take_clip_frames  # ffmpeg; tests pass a fake
    sleep: Callable[[float], None] = time.sleep  # between clip checks and Commons tries
    # Where real video clips come from, in order (Commons, then Pexels with a key); tried
    # before photos. Empty: no real clips.
    real_clip_sources: Sequence[RealClipSource] = ()
    take_diagram_frames: DiagramFrameTaker = take_diagram_frames  # ffmpeg; tests pass a fake


@dataclass(frozen=True)
class CardVideoJobDeps:
    tools: CardVideoTools
    tracer: VideoTracer
    voice: VideoVoice
    video_store: FinishedVideoStore  # where finished videos live (``core.finished_video_store``)
    video_work_dir: Path
    cost_limit_usd: float  # what each run may spend, on top of what earlier runs spent
    today: Callable[[], date] = date.today
    clock: Callable[[], float] = time.monotonic
    attempt_time_limit_seconds: float = VIDEO_ATTEMPT_TIME_LIMIT_SECONDS
    # Told the video's cost so far (Anthropic credit, OpenRouter) after every paid call.
    on_cost_added: Callable[[float, float], None] | None = None


class CardVideoProgress(Protocol):
    """Told what the job is doing, so the board can show it as it goes."""

    def step_started(self, step: VideoStep) -> None: ...
    def step_skipped(self, step: VideoStep) -> None: ...
    def picture_made(self, line: str) -> None: ...


class SilentProgress:
    def step_started(self, step: VideoStep) -> None:
        return None

    def step_skipped(self, step: VideoStep) -> None:
        return None

    def picture_made(self, line: str) -> None:
        return None


def make_card_video(
    *,
    brief_id: str,
    topic: str,
    script: ScriptForm,
    brief_text: str,
    deps: CardVideoJobDeps,
    progress: CardVideoProgress | None = None,
    should_stop: Callable[[], bool] = lambda: False,
) -> VideoOutcome:
    """Make the editorial-stack video of a brief's script. A failure is returned, never raised
    (Ctrl+C still stops it). ``brief_text`` is the brief's text: the on-screen fact check
    accepts words said there as well as in the script."""
    job = _CardVideoJob(
        brief_id, topic, script, brief_text, deps, progress or SilentProgress(), should_stop
    )
    return job.run()


@dataclass(frozen=True)
class _FoundPictures:
    """What finding pictures made: each photo card's picture, and the arrows of the cards that
    name a part."""

    pictures: list[CardPicture]
    arrows: list[CardArrow]


class _CheckedPlan(BaseModel):
    """What the checking step saves: the fact check's notes, read back on a resume."""

    fact_check_notes: list[str]


class _CardVideoJob:
    def __init__(
        self,
        brief_id: str,
        topic: str,
        script: ScriptForm,
        brief_text: str,
        deps: CardVideoJobDeps,
        progress: CardVideoProgress,
        should_stop: Callable[[], bool],
    ) -> None:
        self.brief_id = brief_id
        self.topic = topic
        self.script = script
        self.brief_text = brief_text
        self.deps = deps
        self.tools = deps.tools
        self.progress = progress
        self.should_stop = should_stop
        self.folder = VideoWorkingFolder(deps.video_work_dir / CARD_FOLDER_NAME / brief_id)
        self.card_plan_path = self.folder.root / "card-plan.json"
        self.pictures_dir = self.folder.pictures_dir
        self.arrows_dir = self.folder.root / "arrows"
        # The fact check's notes; its mark says which plan, script and brief were checked.
        self.checked_path = self.folder.root / "card-plan-checked.json"
        self.finished_path = self.folder.root / "finished.json"
        # What the saved voice says: a rewritten script must never reuse the old voice.
        self.voiced_text_path = self.folder.root / "voiced-narration.txt"
        self.ledger_path = self.folder.root / "cost-ledger.json"
        self.ledger = CostLedger(self.ledger_path, on_cost_added=self._cost_added)
        self.current_step: VideoStep = "voicing"
        self.prompts_by_name: dict[str, FetchedPrompt] = {}  # filled before the first step
        self.cost_limit_usd = deps.cost_limit_usd  # raised by what earlier runs spent
        self.deadline = 0.0
        self.timed_out = False

    def run(self) -> VideoOutcome:
        self.folder.root.mkdir(parents=True, exist_ok=True)
        if self.finished_path.exists():
            self._start_fresh()
        self.ledger.start_run()
        self.cost_limit_usd = self.ledger.spent_before_this_run_usd() + self.deps.cost_limit_usd
        self.deadline = self.deps.clock() + self.deps.attempt_time_limit_seconds
        with self.deps.tracer.trace_video(brief_id=self.brief_id, topic=self.topic) as trace:
            try:
                outcome = self._run_steps(trace)
            except (VideoStepError, CostLimitReachedError) as error:
                failure = self._failure(error)
            except (VideoStoppedError, KeyboardInterrupt):
                # Ctrl+C ends the run like a failure, so the owner still sees what it spent.
                failure = self._failed(
                    f"Took too long at {CARD_STEP_LABELS[self.current_step]}"
                    if self.timed_out
                    else STOPPED_REASON
                )
            except Exception:
                logger.exception("card video job for brief %s crashed", self.brief_id)
                failure = self._failed(WENT_WRONG_REASON)
            else:
                trace.set_output(
                    {
                        "status": "ready",
                        "cost_usd": outcome.total_usd,
                        "anthropic_usd": outcome.anthropic_usd,
                        "openrouter_usd": outcome.openrouter_usd,
                        "notes": list(outcome.notes),
                    }
                )
                return outcome
            trace.mark_error(failure.reason or WENT_WRONG_REASON)
            trace.set_output(
                {"status": "failed", "step": failure.failed_step, "cost_usd": failure.total_usd}
            )
            return failure

    # --- the steps ----------------------------------------------------------------------------

    def _run_steps(self, trace: RunSpan) -> VideoOutcome:
        self.prompts_by_name = self._fetch_every_prompt()  # before anything is paid for
        voiceovers = [frame.voiceover for frame in self.script.frames]
        narration = narration_of(frames_to_film(self.script))
        voice_seconds = self._step(
            "voicing",
            trace,
            already_done=lambda: self._saved_voice_of(narration),
            do=lambda: self._voice(narration, trace),
        )
        timings, alignment = self._step(
            "timing",
            trace,
            already_done=lambda: self._saved_exact_timing(len(voiceovers)),
            do=lambda: self._time_the_voice(voiceovers, voice_seconds, trace),
        )
        planned_from = self._planned_from(voiceovers, timings, alignment)
        planned = self._step(
            "planning",
            trace,
            already_done=lambda: self._saved_plan(planned_from),
            do=lambda: self._plan(timings, alignment, planned_from),
        )
        plan = planned.plan
        # Always runs: the pictures and arrows are saved a card at a time and the saved ones are
        # reused.
        found = self._step(
            "making_pictures",
            trace,
            already_done=lambda: None,
            do=lambda: self._find_pictures(plan, alignment, timings.total_seconds),
        )
        pictures, arrows = found.pictures, found.arrows
        plan_fingerprint = fingerprint_of(plan.model_dump_json())
        checked_from = fingerprint_of(plan_fingerprint, self._script_text(), self.brief_text)
        fact_check_notes = self._step(
            "checking",
            trace,
            already_done=lambda: self._saved_fact_check_notes(checked_from),
            do=lambda: self._check(plan, alignment, timings.total_seconds, checked_from),
        )
        page_fingerprint = fingerprint_of(
            plan_fingerprint,
            json.dumps([picture.model_dump(mode="json") for picture in pictures]),
            json.dumps([arrow.model_dump(mode="json") for arrow in arrows]),
            alignment.model_dump_json(),
            str(timings.total_seconds),
            self.voiced_text_path.read_text(encoding="utf-8"),
        )
        render_seconds, audio_mix = self._step(
            "rendering",
            trace,
            already_done=lambda: self._saved_render(page_fingerprint),
            do=lambda: self._mix_and_render(
                plan, alignment, timings.total_seconds, found, page_fingerprint, trace
            ),
        )
        saved = self._step(
            "saving",
            trace,
            already_done=lambda: None,
            do=lambda: self._save(plan, pictures),
        )
        notes = [
            *planned.notes,
            *(picture.note for picture in pictures if picture.note),
            *_missing_diagram_notes(planned.plan, pictures),
            *fact_check_notes,
            *self.ledger.notes(),
            *audio_mix_notes(audio_mix),
        ]
        # The next run makes a new video rather than continuing this one.
        save_text_in_one_piece(self.finished_path, json.dumps({"video": str(saved.video_path)}))
        return self._with_costs(
            VideoOutcome(
                status="ready",
                video_path=saved.video_path,
                credits_path=saved.credits_path,
                file_bytes=saved.file_bytes,
                render_seconds=render_seconds,
                notes=tuple(notes),
                credits=tuple(
                    card_credit_entries(plan, pictures, voice_name=self.deps.voice.name_in_credits)
                ),
            )
        )

    def _step[T](
        self,
        step: VideoStep,
        trace: RunSpan,
        *,
        already_done: Callable[[], T | None],
        do: Callable[[], T],
    ) -> T:
        """Run one step inside its own trace stage, unless its result is saved. OpenRouter's
        own services (voice, hearing) are metered here; Opus calls go into the ledger as they
        are made."""
        self.current_step = step
        if self._should_stop():
            raise VideoStoppedError
        saved = already_done()
        if saved is not None:
            self.progress.step_skipped(step)
            return saved
        self.progress.step_started(step)
        with trace.stage(step, "chain", input={"brief_id": self.brief_id}):
            if step not in ("voicing", "timing"):
                return do()
            with metered() as meter:
                try:
                    return do()
                finally:
                    self.ledger.add_openrouter_spend(step, meter.summary()["total"] or None)

    # --- voicing and timing (as the 3D job) ---------------------------------------------------

    def _saved_voice_of(self, narration: str) -> float | None:
        """The saved voice's length, only when it says exactly this narration."""
        try:
            voiced = self.voiced_text_path.read_text(encoding="utf-8")
        except OSError:
            return None
        if voiced != narration:
            return None
        return saved_voice_seconds(narration, self.folder, self.tools.probe)

    def _voice(self, narration: str, trace: RunSpan) -> float:
        """Voice the narration (removing what the old voice made: timing, mix, render) and
        record what it says."""
        self.voiced_text_path.unlink(missing_ok=True)
        seconds = voice_the_script(
            narration,
            self.folder,
            narrator=self.tools.narrator,
            voice=self.deps.voice,
            probe=self.tools.probe,
            trace=trace,
        )
        save_text_in_one_piece(self.voiced_text_path, narration)
        return seconds

    def _saved_exact_timing(self, frame_count: int) -> tuple[FrameTimings, WordAlignment] | None:
        timings = saved_frame_timings(self.folder, frame_count)
        alignment = saved_word_alignment(self.folder)
        if timings is None or alignment is None or timings.method != "word_timings":
            return None
        return timings, alignment

    def _time_the_voice(
        self, voiceovers: list[str], voice_seconds: float, trace: RunSpan
    ) -> tuple[FrameTimings, WordAlignment]:
        """Exact word timings, or the step fails: cards and captions must land on their
        words."""
        for attempt in (1, 2):
            if attempt == 2:
                self.folder.transcript_path.unlink(missing_ok=True)  # hear the voice afresh
            timings = time_the_frames(
                voiceovers,
                voice_seconds,
                self.folder,
                transcriber=self.tools.transcriber,
                trace=trace,
            )
            exact = self._saved_exact_timing(len(voiceovers))
            if exact is not None:
                return exact
        raise VideoStepError(
            "timing", f"Couldn't time the voice: {timings.rough_reason or 'the words were lost'}"
        )

    # --- planning, pictures and checking ------------------------------------------------------

    def _planned_from(
        self, voiceovers: list[str], timings: FrameTimings, alignment: WordAlignment
    ) -> str:
        """What a saved plan was made from: the script, its word timings (a card must run long
        enough by them) and the plan prompt's text."""
        return fingerprint_of(
            "cards",
            self.topic,
            json.dumps(voiceovers),
            timings.model_dump_json(),
            alignment.model_dump_json(),
            self._prompt(PLAN_CARDS_PROMPT_NAME).text,
        )

    def _saved_plan(self, planned_from: str) -> CardPlanAndNotes | None:
        """The saved plan and its repair notes, while it was made from this script, timing and
        prompt. A plan saved before the notes were kept (a bare plan) has none."""
        if not has_mark(self.card_plan_path, planned_from):
            return None
        try:
            saved = self.card_plan_path.read_bytes()
        except OSError:
            return None
        try:
            return CardPlanAndNotes.model_validate_json(saved)
        except ValidationError:
            pass
        try:
            return CardPlanAndNotes(plan=CardPlan.model_validate_json(saved), notes=[])
        except ValidationError:
            return None  # an unreadable plan is the same as no plan

    def _plan(
        self, timings: FrameTimings, alignment: WordAlignment, planned_from: str
    ) -> CardPlanAndNotes:
        remove_mark(self.card_plan_path)
        planned = plan_the_cards(
            topic=self.topic,
            script=self.script,
            timings=timings,
            alignment=alignment,
            llm=self.tools.llm,
            prompt=self._prompt(PLAN_CARDS_PROMPT_NAME),
            ledger=self.ledger,
            cost_limit_usd=self.cost_limit_usd,
        )
        save_text_in_one_piece(self.card_plan_path, planned.model_dump_json(indent=2))
        save_mark(self.card_plan_path, planned_from)
        return planned

    def _find_pictures(
        self, plan: CardPlan, alignment: WordAlignment, total_seconds: float
    ) -> _FoundPictures:
        """The clips and photos first, then the arrows on the photos."""
        times = card_times(plan, alignment, total_seconds)
        card_seconds = {
            card.id: shown.end - shown.start for card, shown in zip(plan.cards, times, strict=True)
        }
        pictures = find_card_pictures(
            plan,
            self.script,
            tools=CardPictureTools(
                commons=self.tools.commons,
                photo_search_usd=self.tools.photo_search_usd,
                picker=self.tools.llm,
                image_maker=self.tools.image_maker,
                shrink=self.tools.shrink,
                clip_maker=self.tools.clip_maker,
                real_clip_sources=self.tools.real_clip_sources,
                take_frames=self.tools.take_clip_frames,
                sleep=self.tools.sleep,
                diagram_renderer=self.tools.renderer,
                take_diagram_frames=self.tools.take_diagram_frames,
            ),
            pictures_dir=self.pictures_dir,
            prompt=self._prompt(PICK_PHOTO_PROMPT_NAME),
            fetch_prompt=self._prompt,
            ledger=self.ledger,
            cost_limit_usd=self.cost_limit_usd,
            progress=self.progress,
            should_stop=self._should_stop,
            topic=self.topic,
            card_seconds=card_seconds,
            card_words=_words_by_card(plan, alignment, times),
        )
        arrows = place_card_arrows(
            plan,
            self.script,
            pictures,
            tools=ArrowPlacingTools(
                llm=self.tools.llm,
                crop_to_card_view=self.tools.crop_to_card_view,
                mark_the_tip=self.tools.mark_the_tip,
            ),
            pictures_dir=self.pictures_dir,
            arrows_dir=self.arrows_dir,
            fetch_prompt=self._prompt,
            ledger=self.ledger,
            cost_limit_usd=self.cost_limit_usd,
            progress=self.progress,
            should_stop=self._should_stop,
        )
        return _FoundPictures(pictures=pictures, arrows=arrows)

    def _check(
        self, plan: CardPlan, alignment: WordAlignment, total_seconds: float, checked_from: str
    ) -> list[str]:
        """The plan's free rules once more, then the on-screen fact check. Planning repaired
        the plan, so the rules find nothing unless something is badly wrong; then the video
        fails with the first problems. Words the fact check can't find in the script or the
        brief are notes, returned and saved; they never fail the video."""
        problems = find_card_plan_problems(
            plan, self.script, alignment, total_seconds, topic=self.topic
        )
        if problems:
            raise VideoStepError(
                "checking",
                "The card plan broke its rules: "
                + " ".join(problems[:PROBLEMS_SHOWN_IN_THE_FAILURE]),
            )
        fact_check_notes = find_on_screen_fact_problems(
            _words_shown_on_cards(plan),
            script_text=self._script_text(),
            brief_text=self.brief_text,
        )
        remove_mark(self.checked_path)
        save_text_in_one_piece(
            self.checked_path,
            _CheckedPlan(fact_check_notes=fact_check_notes).model_dump_json(indent=2),
        )
        save_mark(self.checked_path, checked_from)
        return fact_check_notes

    def _saved_fact_check_notes(self, checked_from: str) -> list[str] | None:
        """The saved check's notes (an empty list when it found none), or ``None`` when this
        plan, script and brief weren't checked, or the saved check can't be read."""
        if not has_mark(self.checked_path, checked_from):
            return None
        try:
            saved = _CheckedPlan.model_validate_json(self.checked_path.read_bytes())
        except (OSError, ValidationError):
            return None  # an unreadable check is the same as no check
        return saved.fact_check_notes

    def _script_text(self) -> str:
        """Everything the script says or shows: each frame's voiceover and on-screen text."""
        parts: list[str] = []
        for frame in self.script.frames:
            parts.extend([frame.voiceover, frame.on_screen_text])
        return "\n".join(parts)

    def _fetch_every_prompt(self) -> dict[str, FetchedPrompt]:
        """Every video prompt by name; one that can't be used fails the video."""
        prompts_by_name: dict[str, FetchedPrompt] = {}
        for name in VIDEO_CARD_PROMPT_NAMES:
            try:
                prompts_by_name[name] = self.tools.prompts.get(name)
            except PromptUnavailableError as error:
                logger.error("%s", error.error_detail())
                unreadable = f"Couldn't fetch the {name} prompt from {error.looked_in}"
                raise VideoStepError(
                    self.current_step, reason_for_the_card(error, unreadable)
                ) from error
        return prompts_by_name

    def _prompt(self, name: str) -> FetchedPrompt:
        return self.prompts_by_name[name]

    # --- rendering and saving -----------------------------------------------------------------

    def _saved_render(self, page_fingerprint: str) -> tuple[float, AudioMixRecord] | None:
        if not has_mark(self.folder.rendered_video_path, page_fingerprint):
            return None
        try:
            audio_mix = AudioMixRecord.model_validate_json(self.folder.audio_mix_path.read_bytes())
        except (OSError, ValueError):
            return None
        return 0.0, audio_mix

    def _mix_and_render(
        self,
        plan: CardPlan,
        alignment: WordAlignment,
        total_seconds: float,
        found: _FoundPictures,
        page_fingerprint: str,
        trace: RunSpan,
    ) -> tuple[float, AudioMixRecord]:
        """The voice mixed alone (as long as the page's voice clip), the page built, rendered
        and checked for its length, then moved into place with its mark."""
        audio_mix = mix_the_voice_alone(
            self.folder, total_seconds, mixer=self.tools.audio_mixer, trace=trace
        )
        build_card_project(
            self.folder.render_dir,
            plan=plan,
            script=self.script,
            alignment=alignment,
            total_seconds=total_seconds,
            pictures=_photos_by_card(found.pictures),
            pictures_dir=self.pictures_dir,
            audio_path=self.folder.mixed_audio_path if audio_mix.mixed else self.folder.voice_path,
            arrow_tips=_arrow_tips_by_card(found.arrows),
            diagrams=_diagrams_by_card(found.pictures),
        )
        unchecked = partial_path_for(self.folder.rendered_video_path)
        unchecked.unlink(missing_ok=True)
        started = self.deps.clock()
        try:
            self.tools.renderer.render(self.folder.render_dir, unchecked, self._should_stop)
            render_seconds = self.deps.clock() - started
            problem = video_problem(
                self.tools.probe(unchecked), expected_seconds=card_video_seconds(total_seconds)
            )
            if problem is not None:
                raise VideoStepError("rendering", f"Couldn't render: {problem}", unchecked)
            move_into_place(unchecked, self.folder.rendered_video_path)
            save_mark(self.folder.rendered_video_path, page_fingerprint)
        finally:
            unchecked.unlink(missing_ok=True)  # a half-made or rejected video is never kept
        return render_seconds, audio_mix

    def _save(self, plan: CardPlan, pictures: Sequence[CardPicture]) -> SavedVideo:
        """Put the video and its credits in the video library, then drop the working folder's
        copy of the video: the library holds the one copy."""
        credits_text = card_credits_text(
            self.topic, plan, pictures, voice_name=self.deps.voice.name_in_credits
        )
        try:
            saved = self.deps.video_store.save_video(
                topic=self.topic,
                day=self.deps.today(),
                rendered_video=self.folder.rendered_video_path,
                credits_text=credits_text,
            )
        except OSError as error:
            raise VideoStepError(
                "saving",
                f"Couldn't save the video: the video library couldn't be written to "
                f"({error.strerror or type(error).__name__})",
            ) from None
        if saved.file_bytes == self.folder.rendered_video_path.stat().st_size:
            self.folder.remove_what_a_saved_video_no_longer_needs()
        return saved

    # --- cost, time and stopping --------------------------------------------------------------

    def _cost_added(self, ledger: CostLedger) -> None:
        if self.deps.on_cost_added is not None:
            self.deps.on_cost_added(ledger.anthropic_usd(), ledger.openrouter_and_exa_usd())

    def _should_stop(self) -> bool:
        """The owner stopped the run, or it has run out of its time."""
        if self.should_stop():
            return True
        if self.deps.clock() > self.deadline:
            self.timed_out = True
            return True
        return False

    def _start_fresh(self) -> None:
        """After a saved video, the next run makes a new one: everything after the timing goes
        (the voice and timing are kept while they still fit the script), and so do the pictures,
        the arrows and the cost ledger."""
        for path in (
            self.card_plan_path,
            self.checked_path,
            self.folder.rendered_video_path,
            self.ledger_path,
        ):
            path.unlink(missing_ok=True)
            remove_mark(path)
        shutil.rmtree(self.pictures_dir, ignore_errors=True)
        shutil.rmtree(self.arrows_dir, ignore_errors=True)
        self.finished_path.unlink(missing_ok=True)

    def _with_costs(self, outcome: VideoOutcome) -> VideoOutcome:
        """The outcome with what this run and every run of the video spent."""
        ledger = self.ledger
        return replace(
            outcome,
            anthropic_usd=ledger.anthropic_usd(),
            openrouter_usd=ledger.openrouter_and_exa_usd(),
            total_usd=ledger.total_usd(),
            run_anthropic_usd=ledger.anthropic_usd(this_run_only=True),
            run_openrouter_usd=ledger.openrouter_and_exa_usd(this_run_only=True),
            run_total_usd=ledger.total_usd(this_run_only=True),
        )

    # --- ending -------------------------------------------------------------------------------

    def _failure(
        self, error: VideoStepError | VideoStepError | CostLimitReachedError
    ) -> VideoOutcome:
        if isinstance(error, CostLimitReachedError):
            return self._failed(str(error))
        if isinstance(error, VideoStepError):
            self.current_step = error.step
        if error.reason.startswith(RENDER_TOO_SLOW_START):
            how_long = error.reason.removeprefix(RENDER_TOO_SLOW_START)
            return self._failed(f"Took too long at Rendering (more than {how_long})", error.file)
        # The shared voicing helper raises the photo video's step error; its step is the one
        # running.
        return self._failed(error.reason, error.file)

    def _failed(self, reason: str, file: Path | None = None) -> VideoOutcome:
        if file is not None:
            logger.error(
                "card video for brief %s failed at %s: %s (%s)",
                self.brief_id,
                self.current_step,
                reason,
                file,
            )
        return self._with_costs(
            VideoOutcome(status="failed", failed_step=self.current_step, reason=reason, file=file)
        )


def _words_shown_on_cards(plan: CardPlan) -> list[OnScreenText]:
    """The words each card shows that make a claim, as the page shows them: a number card's
    number (its headline when it has none) with its unit, and any other card's headline and
    sub-line. Credit lines, place labels and captions aren't here: they are copied from Commons
    or the script word for word."""
    shown: list[OnScreenText] = []
    for position, card in enumerate(plan.cards, start=1):
        where = f"Card {position}"
        if card.kind == "number":
            number = (card.number or card.headline).strip()
            number_and_unit = f"{number} {card.unit}" if card.unit else number
            shown.append(OnScreenText(where=f"{where} number", text=number_and_unit))
            continue
        shown.append(OnScreenText(where=f"{where} headline", text=card.headline))
        if card.sub_line:
            shown.append(OnScreenText(where=f"{where} sub-line", text=card.sub_line))
    return shown


def _photos_by_card(pictures: Sequence[CardPicture]) -> dict[str, CardPhoto | None]:
    """What the page needs of each photo card's picture: its file, credit line and any AI clip,
    or ``None`` when it has none (another card's photo then stays on screen)."""
    return {
        picture.card_id: (
            CardPhoto(
                file=picture.file,
                credit=picture.credit_line or "",
                clip_file=picture.clip_file,
                clip_seconds=picture.clip_seconds,
                stand_in_label=picture.place_label if picture.stand_in else None,
            )
            if picture.file is not None
            else None
        )
        for picture in pictures
    }


def _diagrams_by_card(pictures: Sequence[CardPicture]) -> dict[str, DiagramDrawing]:
    return {one.card_id: one.diagram for one in pictures if one.diagram is not None}


def _missing_diagram_notes(plan: CardPlan, pictures: Sequence[CardPicture]) -> list[str]:
    """A note for each card that explains a hidden process but has no diagram of it."""
    cards_with_a_diagram = _diagrams_by_card(pictures)
    return [
        f'No diagram could be drawn for "{card.headline}", so it isn\'t explained by a drawing'
        for card in plan.cards
        if card.hidden_process and card.id not in cards_with_a_diagram
    ]


def _words_by_card(
    plan: CardPlan, alignment: WordAlignment, times: Sequence[CardTime]
) -> dict[str, list[SpokenWord]]:
    """Each card's words, with their seconds counted from when the card appears."""
    return {
        card.id: [
            SpokenWord(text=word.text, second=max(word.start - shown.start, 0.0))
            for word in alignment.words
            if word.frame_number in card.frames
        ]
        for card, shown in zip(plan.cards, times, strict=True)
    }


def _arrow_tips_by_card(arrows: Sequence[CardArrow]) -> dict[str, ArrowTip]:
    """The tips the page draws arrows onto, by card id; a card with no tip has no arrow."""
    return {
        arrow.card_id: ArrowTip(x=arrow.tip_x, y=arrow.tip_y)
        for arrow in arrows
        if arrow.tip_x is not None and arrow.tip_y is not None
    }
