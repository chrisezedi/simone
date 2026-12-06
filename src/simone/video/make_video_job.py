"""The video job: make one board brief's video, step by step, and record it on its row.

Where it sits: the brief's video row is put in ``making`` (``start_video``) -> **this job** runs
the five steps -> the row ends ``ready`` (saved to Downloads) or ``failed`` (with the step and a
plain reason). Today the ``make_video`` command runs it; later the server's video pool will.

For each step, in order:
1. stop if asked to (between steps; the picture step also checks between frames);
2. record the step on the row (a guarded write: if the row is no longer ``making``, stop);
3. skip it when its output is already saved and passes its check (a retry picks up here);
4. otherwise run it inside its own trace stage, adding what it cost to the job record.

A step's ``VideoStepError`` becomes the failed row, with the step and the plain reason; raw
provider errors only reach the log. Whatever else happens, even Ctrl+C or a crash, the
``finally`` marks a row still ``making`` as failed, so the "one making" lock is always released.
"""

import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal, Protocol

from pydantic import ValidationError

from scriptwriter.script_form import ScriptForm
from simone.config import VideoVoice
from simone.costs import metered
from simone.db.connection import SessionFactory
from simone.db.videos_repo import (
    VIDEO_INTERRUPTED_REASON,
    VideoRecord,
    fail_video,
    finish_video,
    get_script_to_film,
    get_video_for_brief,
    record_saved_folder,
    record_video_step,
)
from simone.tracing import RunSpan, VideoTracer
from simone.video.audio_mix import (
    AudioMixer,
    AudioMixRecord,
    audio_mix_notes,
    mix_the_audio,
    saved_audio_mix,
)
from simone.video.captions import CaptionGroup, build_caption_groups
from simone.video.credits_text import credits_as_data
from simone.video.film_frames import FilmFrame, frames_to_film, narration_of
from simone.video.finding_pictures import (
    PictureFindingTools,
    find_pictures,
    pictures_already_found,
)
from simone.video.frame_pictures import FramePicture, closest_photo_note, reused_picture_note
from simone.video.frame_timing import (
    FrameTimings,
    saved_frame_timings,
    time_the_frames,
    timing_note,
)
from simone.video.media_checks import ProbedMedia
from simone.video.rendering import VideoRenderer, render_the_video, saved_render_is_valid
from simone.video.saving import SavedVideo, save_the_video
from simone.video.video_steps import VideoStep, VideoStepError, VideoStoppedError
from simone.video.video_working_folder import VideoWorkingFolder
from simone.video.voicing import Narrator, saved_voice_seconds, voice_the_script
from simone.video.word_timing import VoiceTranscriber, saved_word_alignment

logger = logging.getLogger(__name__)

WENT_WRONG_REASON = "Something went wrong"
NO_READY_SCRIPT_REASON = "Couldn't make the video: the brief has no ready script"
UNREADABLE_SCRIPT_REASON = "Couldn't make the video: the script couldn't be read"


@dataclass(frozen=True)
class VideoAgentTools:
    """The outside services and programs the steps use. Tests pass fakes."""

    pictures: PictureFindingTools
    narrator: Narrator
    transcriber: VoiceTranscriber
    renderer: VideoRenderer
    audio_mixer: AudioMixer
    probe: Callable[[Path], ProbedMedia | None]  # media_checks.probe_media


@dataclass(frozen=True)
class VideoJobDeps:
    sessions: SessionFactory
    tools: VideoAgentTools
    tracer: VideoTracer
    voice: VideoVoice
    videos_dir: Path
    music_dir: Path  # the optional music library (config.DEFAULT_MUSIC_DIR)
    today: Callable[[], date] = date.today
    clock: Callable[[], float] = time.monotonic


class VideoProgress(Protocol):
    """Told what the job is doing, so the command can print it as it goes."""

    def step_started(self, step: VideoStep) -> None: ...
    def step_skipped(self, step: VideoStep) -> None: ...
    def frame_has_picture(self, picture: FramePicture, frame_count: int) -> None: ...


class SilentProgress:
    def step_started(self, step: VideoStep) -> None:
        return None

    def step_skipped(self, step: VideoStep) -> None:
        return None

    def frame_has_picture(self, picture: FramePicture, frame_count: int) -> None:
        return None


@dataclass(frozen=True)
class VideoJobOutcome:
    status: Literal["ready", "failed"]
    failed_step: VideoStep | None = None
    reason: str | None = None
    file: Path | None = None  # the file a failure is about, when there is one
    saved: SavedVideo | None = None
    cost_usd: float | None = None
    render_seconds: float | None = None
    notes: tuple[str, ...] = ()
    pictures: tuple[FramePicture, ...] = ()


def make_video(
    brief_id: str,
    deps: VideoJobDeps,
    *,
    progress: VideoProgress | None = None,
    should_stop: Callable[[], bool] = lambda: False,
) -> VideoJobOutcome:
    """Make the video of a brief whose video row is ``making``. Never leaves it ``making``."""
    reason_if_still_making = WENT_WRONG_REASON
    try:
        return _VideoJob(brief_id, deps, progress or SilentProgress(), should_stop).run()
    except VideoStoppedError:
        reason_if_still_making = VIDEO_INTERRUPTED_REASON
        return VideoJobOutcome(status="failed", reason=VIDEO_INTERRUPTED_REASON)
    except KeyboardInterrupt:
        reason_if_still_making = VIDEO_INTERRUPTED_REASON
        raise
    except Exception:
        logger.exception("video job for brief %s crashed", brief_id)
        return VideoJobOutcome(status="failed", reason=WENT_WRONG_REASON)
    finally:
        _fail_if_still_making(deps, brief_id, reason_if_still_making)


def _fail_if_still_making(deps: VideoJobDeps, brief_id: str, reason: str) -> None:
    """Guarded, so a video that ended (ready or failed) is left alone. Best effort: a database
    outage is logged, never raised; the server's startup sweep catches what is left."""
    try:
        with deps.sessions() as session:
            fail_video(session, brief_id, reason=reason)
    except Exception:
        logger.exception("could not mark the video of brief %s failed", brief_id)


def picture_notes(pictures: Sequence[FramePicture]) -> list[str]:
    """A note for each frame whose picture is a fallback: the closest photo, or a reused one."""
    notes: list[str] = []
    for picture in pictures:
        if picture.kind == "closest_photo":
            notes.append(closest_photo_note(picture.frame_number))
        elif picture.kind == "reused" and picture.reused_from_frame is not None:
            notes.append(reused_picture_note(picture.frame_number, picture.reused_from_frame))
    return notes


class _VideoJob:
    def __init__(
        self,
        brief_id: str,
        deps: VideoJobDeps,
        progress: VideoProgress,
        should_stop: Callable[[], bool],
    ) -> None:
        self.brief_id = brief_id
        self.deps = deps
        self.tools = deps.tools
        self.progress = progress
        self.should_stop = should_stop

    def run(self) -> VideoJobOutcome:
        with self.deps.sessions() as session:
            video = get_video_for_brief(session, self.brief_id)
            script = get_script_to_film(session, self.brief_id)
        if video is None or video.status != "making":
            raise RuntimeError(f"brief {self.brief_id} has no video being made")
        if script is None:
            return self._fail("finding_pictures", NO_READY_SCRIPT_REASON, None, None)
        try:
            frames = frames_to_film(ScriptForm.model_validate(script.script))
        except ValidationError:
            logger.exception("brief %s's script can't be read", self.brief_id)
            return self._fail("finding_pictures", UNREADABLE_SCRIPT_REASON, None, None)
        folder = VideoWorkingFolder(Path(video.working_dir))
        folder.root.mkdir(parents=True, exist_ok=True)
        with self.deps.tracer.trace_video(brief_id=self.brief_id, topic=script.topic) as trace:
            try:
                outcome = self._run_steps(frames, script.topic, video, folder, trace)
            except VideoStepError as step_error:
                trace.mark_error(step_error.reason)
                trace.set_output({"status": "failed", "step": step_error.step})
                return self._fail(
                    step_error.step, step_error.reason, step_error.file, folder, trace.trace_id
                )
            trace.set_output(
                {
                    "status": "ready",
                    "video_path": str(outcome.saved.video_path) if outcome.saved else None,
                    "cost_usd": outcome.cost_usd,
                    "notes": list(outcome.notes),
                }
            )
            trace_id = trace.trace_id
        return self._finish(outcome, folder, trace_id)

    # --- the steps ----------------------------------------------------------------------------

    def _run_steps(
        self,
        frames: list[FilmFrame],
        topic: str,
        video: VideoRecord,
        folder: VideoWorkingFolder,
        trace: RunSpan,
    ) -> VideoJobOutcome:
        pictures = self._step(
            "finding_pictures",
            trace,
            folder,
            already_done=lambda: pictures_already_found(frames, folder, self.tools.pictures),
            do=lambda: find_pictures(
                frames,
                folder,
                self.tools.pictures,
                trace,
                should_stop=self.should_stop,
                on_frame_found=lambda p: self.progress.frame_has_picture(p, len(frames)),
            ),
        )
        narration = narration_of(frames)
        voice_seconds = self._step(
            "voicing",
            trace,
            folder,
            already_done=lambda: saved_voice_seconds(narration, folder, self.tools.probe),
            do=lambda: voice_the_script(
                narration,
                folder,
                narrator=self.tools.narrator,
                voice=self.deps.voice,
                probe=self.tools.probe,
                trace=trace,
            ),
        )
        timings: FrameTimings = self._step(
            "timing",
            trace,
            folder,
            already_done=lambda: saved_frame_timings(folder, len(frames)),
            do=lambda: time_the_frames(
                [frame.voiceover for frame in frames],
                voice_seconds,
                folder,
                transcriber=self.tools.transcriber,
                trace=trace,
            ),
        )
        render_seconds = self._step(
            "rendering",
            trace,
            folder,
            already_done=lambda: self._saved_render_seconds(folder, timings),
            do=lambda: self._mix_and_render(topic, pictures, timings, folder, trace),
        )
        audio_mix = saved_audio_mix(folder, timings.total_seconds)
        saved = self._step(
            "saving",
            trace,
            folder,
            already_done=lambda: None,  # always done: it's quick, and it ends the video
            do=lambda: save_the_video(
                topic=topic,
                pictures=pictures,
                folder=folder,
                videos_dir=self.deps.videos_dir,
                folder_from_an_earlier_try=(
                    Path(video.saved_folder_path) if video.saved_folder_path else None
                ),
                remember_folder=self._remember_folder,
                voice_name=self.deps.voice.name_in_credits,
                today=self.deps.today(),
                music_credit=audio_mix.music.credit_line
                if audio_mix is not None and audio_mix.music is not None
                else None,
            ),
        )
        notes = picture_notes(pictures)
        notes.append(timing_note(timings))
        if audio_mix is not None:
            notes.extend(audio_mix_notes(audio_mix))
        return VideoJobOutcome(
            status="ready",
            saved=saved,
            cost_usd=folder.read_job_record().total_cost_usd(),
            render_seconds=render_seconds,
            notes=tuple(notes),
            pictures=tuple(pictures),
        )

    def _step[T](
        self,
        step: VideoStep,
        trace: RunSpan,
        folder: VideoWorkingFolder,
        *,
        already_done: Callable[[], T | None],
        do: Callable[[], T],
    ) -> T:
        """Run one step inside its own trace stage. Calls the step traces by hand open on
        ``trace`` too; Langfuse nests them under this step's stage, which is open."""
        if self.should_stop():
            raise VideoStoppedError
        with self.deps.sessions() as session:
            if not record_video_step(session, self.brief_id, step):
                raise VideoStoppedError  # the row was ended meanwhile (e.g. by shutdown)
        saved = already_done()
        if saved is not None:
            self.progress.step_skipped(step)
            return saved
        self.progress.step_started(step)
        with trace.stage(step, "chain", input={"brief_id": self.brief_id}), metered() as meter:
            try:
                return do()
            finally:
                folder.add_spending(step, meter.summary()["total"])

    def _mix_and_render(
        self,
        topic: str,
        pictures: Sequence[FramePicture],
        timings: FrameTimings,
        folder: VideoWorkingFolder,
        trace: RunSpan,
    ) -> float:
        """The rendering step: mix the audio (reusing a saved mix), build the captions from the
        saved word timings (none when the timing is rough), then render."""
        audio_mix = self._saved_or_new_mix(topic, timings, folder, trace)
        return render_the_video(
            pictures,
            timings,
            folder,
            renderer=self.tools.renderer,
            probe=self.tools.probe,
            should_stop=self.should_stop,
            clock=self.deps.clock,
            captions=self._captions(pictures, timings, folder),
            audio_path=folder.mixed_audio_path if audio_mix.mixed else None,
        )

    def _saved_or_new_mix(
        self, topic: str, timings: FrameTimings, folder: VideoWorkingFolder, trace: RunSpan
    ) -> AudioMixRecord:
        saved = saved_audio_mix(folder, timings.total_seconds)
        if saved is not None:
            return saved
        return mix_the_audio(
            topic,
            folder,
            timings.total_seconds,
            mixer=self.tools.audio_mixer,
            music_dir=self.deps.music_dir,
            trace=trace,
        )

    @staticmethod
    def _captions(
        pictures: Sequence[FramePicture], timings: FrameTimings, folder: VideoWorkingFolder
    ) -> list[CaptionGroup]:
        alignment = saved_word_alignment(folder)
        if alignment is None:
            return []
        focal_y = {picture.frame_number: picture.focal_y for picture in pictures}
        return build_caption_groups(alignment, timings, focal_y)

    def _saved_render_seconds(
        self, folder: VideoWorkingFolder, timings: FrameTimings
    ) -> float | None:
        if not saved_render_is_valid(folder, timings, self.tools.probe):
            return None
        return folder.read_job_record().render_seconds or 0.0

    def _remember_folder(self, video_folder: Path) -> None:
        with self.deps.sessions() as session:
            if not record_saved_folder(session, self.brief_id, str(video_folder)):
                raise VideoStoppedError

    # --- ending -------------------------------------------------------------------------------

    def _finish(
        self, outcome: VideoJobOutcome, folder: VideoWorkingFolder, trace_id: str | None
    ) -> VideoJobOutcome:
        saved = outcome.saved
        if saved is None:
            raise RuntimeError("the saving step returned nothing")
        with self.deps.sessions() as session:
            finished = finish_video(
                session,
                self.brief_id,
                folder_path=str(saved.folder),
                video_path=str(saved.video_path),
                credits=credits_as_data(outcome.pictures),
                notes=list(outcome.notes),
                cost_usd=outcome.cost_usd,
                render_seconds=outcome.render_seconds,
                file_bytes=saved.file_bytes,
                langfuse_trace_id=trace_id,
            )
        if not finished:
            raise VideoStoppedError  # ended meanwhile: keep the working folder for a retry
        folder.delete()
        return outcome

    def _fail(
        self,
        step: VideoStep,
        reason: str,
        file: Path | None,
        folder: VideoWorkingFolder | None,
        trace_id: str | None = None,
    ) -> VideoJobOutcome:
        cost_usd = folder.read_job_record().total_cost_usd() if folder else None
        with self.deps.sessions() as session:
            fail_video(
                session,
                self.brief_id,
                reason=reason,
                step=step,
                cost_usd=cost_usd,
                langfuse_trace_id=trace_id,
            )
        if file is not None:
            logger.error(
                "video for brief %s failed at %s: %s (%s)", self.brief_id, step, reason, file
            )
        return VideoJobOutcome(
            status="failed", failed_step=step, reason=reason, file=file, cost_usd=cost_usd
        )
