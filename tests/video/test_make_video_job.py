"""The video job end to end, on the real test database with every outside service faked:
a full run, a failure that names its step, a retry that skips the finished steps, and the
``finally`` that never leaves a video ``making``."""

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlmodel import Session

from simone.config import VIDEO_VOICE, VideoVoice
from simone.costs import add_cost
from simone.db.connection import session_factory
from simone.db.scripts_repo import finish_script, record_script_prompt_and_model
from simone.db.videos_repo import VIDEO_INTERRUPTED_REASON, get_video_for_brief
from simone.tracing import NoopVideoTracer
from simone.video.finding_pictures import PictureFindingTools
from simone.video.frame_pictures import FramePicture
from simone.video.make_video_job import (
    WENT_WRONG_REASON,
    VideoAgentTools,
    VideoJobDeps,
    make_video,
)
from simone.video.media_checks import ProbedMedia, ProbedStream
from simone.video.openrouter_media_client import MediaCallError
from simone.video.start_video import start_video
from simone.video.video_steps import VideoStep, VideoStepError
from simone.video.voice_transcript import SpokenWord, VoiceTranscript
from tests.db.test_scripts_repo import make_finished_brief
from tests.scriptwriter.test_write_script import make_script
from tests.video.test_audio_mix import FakeMixer
from tests.video.test_finding_pictures import (
    GOOD_PICTURE,
    FakeChooser,
    FakeCommons,
    FakeLibrary,
    FakePictureMaker,
    fits,
    photo,
)
from tests.video.test_music import LIBRARY, write_library

# The script's narration, "What does airplane mode really do? Now you know.", is 48
# characters: 3 s of voice is a plausible 16 characters a second.
VOICE_SECONDS = 3.0
VIDEO_SECONDS = VOICE_SECONDS + 0.5


def fake_probe(path: Path) -> ProbedMedia | None:
    """Fake files say what they are: GOOD (a picture), AUDIO:<s> or VIDEO:<s>."""
    data = path.read_bytes() if path.is_file() else b""
    if data.startswith(b"GOOD"):
        stream = ProbedStream(codec_type="video", codec_name="mjpeg", width=1000, height=1000)
        return ProbedMedia(format_name="jpeg_pipe", duration_seconds=None, streams=[stream])
    kind, _, seconds = data.decode(errors="replace").partition(":")
    if kind == "AUDIO":
        stream = ProbedStream(codec_type="audio", codec_name="mp3")
        return ProbedMedia(format_name="mp3", duration_seconds=float(seconds), streams=[stream])
    if kind == "VIDEO":
        stream = ProbedStream(codec_type="video", codec_name="h264", width=1080, height=1920)
        return ProbedMedia(format_name="mp4", duration_seconds=float(seconds), streams=[stream])
    return None


@dataclass
class FakeNarrator:
    texts: list[str] = field(default_factory=list)

    def speak(self, text: str, voice: VideoVoice) -> bytes:
        self.texts.append(text)
        add_cost("llm", 0.01)
        return f"AUDIO:{VOICE_SECONDS}".encode()


HEARD_WORDS = ["What", "does", "airplane", "mode", "really", "do?", "Now", "you", "know."]


@dataclass
class FakeTranscriber:
    """Hears the script's words, 0.3 s apart; ``fails`` makes it fail instead."""

    fails: bool = False
    calls: int = 0

    def transcribe_words(self, audio: bytes, *, audio_format: str, model: str) -> VoiceTranscript:
        self.calls += 1
        if self.fails:
            raise MediaCallError("http", "down", 503)
        add_cost("llm", 0.001)
        words = [
            SpokenWord(text=text, start=index * 0.3, end=index * 0.3 + 0.3)
            for index, text in enumerate(HEARD_WORDS)
        ]
        return VoiceTranscript(words=words, cost_usd=0.001)


@dataclass
class FakeRenderer:
    failures: list[BaseException] = field(default_factory=list)
    renders: int = 0
    pages: list[str] = field(default_factory=list)

    def render(self, project_dir: Path, output_path: Path, should_stop: object) -> None:
        self.renders += 1
        self.pages.append((project_dir / "index.html").read_text())
        if self.failures:
            raise self.failures.pop(0)
        output_path.write_bytes(f"VIDEO:{VIDEO_SECONDS}".encode())


@dataclass
class RecordedProgress:
    events: list[tuple[str, VideoStep]] = field(default_factory=list)

    def step_started(self, step: VideoStep) -> None:
        self.events.append(("started", step))

    def step_skipped(self, step: VideoStep) -> None:
        self.events.append(("skipped", step))

    def frame_has_picture(self, picture: FramePicture, frame_count: int) -> None:
        return None


@dataclass
class Setup:
    deps: VideoJobDeps
    library: FakeLibrary
    narrator: FakeNarrator
    renderer: FakeRenderer
    transcriber: FakeTranscriber
    mixer: FakeMixer
    work_dir: Path
    videos_dir: Path


@pytest.fixture
def setup(session: Session, migrated_engine: sa.Engine, tmp_path: Path) -> Setup:
    library = FakeLibrary({"cat pushing glass": [photo("a"), photo("b")]})
    narrator = FakeNarrator()
    renderer = FakeRenderer()
    transcriber = FakeTranscriber()
    mixer = FakeMixer()
    write_library(tmp_path / "music", LIBRARY)
    tools = VideoAgentTools(
        pictures=PictureFindingTools(
            library=library,
            commons=FakeCommons(),
            chooser=FakeChooser(fits()),
            picture_maker=FakePictureMaker([GOOD_PICTURE] * 4),
            ai_picture_model="google/gemini-nano-banana-2.1",
            probe=fake_probe,
        ),
        narrator=narrator,
        transcriber=transcriber,
        renderer=renderer,
        audio_mixer=mixer,
        probe=fake_probe,
    )
    deps = VideoJobDeps(
        sessions=session_factory(migrated_engine),
        tools=tools,
        tracer=NoopVideoTracer(),
        voice=VIDEO_VOICE,
        videos_dir=tmp_path / "Simone Videos",
        music_dir=tmp_path / "music",
        today=lambda: date(2026, 12, 3),
    )
    return Setup(
        deps,
        library,
        narrator,
        renderer,
        transcriber,
        mixer,
        tmp_path / "work",
        tmp_path / "Simone Videos",
    )


def finish_the_script(session: Session, brief_id: str) -> None:
    record_script_prompt_and_model(session, brief_id, prompt_version=1, model="m")
    finish_script(
        session,
        brief_id,
        script=make_script().model_dump(mode="json"),
        storyboard_markdown="md",
        cost_usd=None,
        duration_seconds=None,
        langfuse_trace_id=None,
    )


def brief_ready_to_film(session: Session, setup: Setup) -> str:
    brief_id = make_finished_brief(session, topic="Airplane mode")
    finish_the_script(session, brief_id)
    assert start_video(session, brief_id, setup.work_dir).outcome == "started"
    return brief_id


def test_a_full_run_saves_the_video_and_its_credits(session: Session, setup: Setup) -> None:
    brief_id = brief_ready_to_film(session, setup)
    progress = RecordedProgress()

    outcome = make_video(brief_id, setup.deps, progress=progress)

    assert outcome.status == "ready"
    folder = setup.videos_dir / "2026-12-03 Airplane mode"
    assert sorted(p.name for p in folder.iterdir()) == ["Airplane mode.mp4", "credits.txt"]
    assert [event for event, _ in progress.events] == ["started"] * 5
    video = get_video_for_brief(session, brief_id)
    assert video is not None
    assert video.status == "ready"
    assert video.video_path == str(folder / "Airplane mode.mp4")
    assert video.credits is not None and len(video.credits) == 2
    assert video.notes is not None
    assert "Frames timed exactly from the voice's words (100% heard)" in video.notes
    assert 'Music: "Easy Lemon" (Kevin MacLeod, incompetech.com)' in video.notes
    assert "Loudness: -14.0 LUFS, true peak -1.0 dBTP" in video.notes
    assert 'Music: "Easy Lemon" Kevin MacLeod' in (folder / "credits.txt").read_text()
    page = setup.renderer.pages[0]
    assert 'class="clip caption-group' in page  # exact timing: captions
    assert 'src="assets/mixed-audio.wav"' in page
    assert float(video.cost_usd or 0) == pytest.approx(0.011)  # the voice and its transcript
    assert video.file_bytes == len(f"VIDEO:{VIDEO_SECONDS}")
    assert not (setup.work_dir / brief_id).exists()  # the working folder is deleted
    assert setup.narrator.texts == ["What does airplane mode really do? Now you know."]


def test_a_failed_render_is_recorded_and_a_retry_skips_the_finished_steps(
    session: Session, setup: Setup
) -> None:
    brief_id = brief_ready_to_film(session, setup)
    setup.renderer.failures.append(
        VideoStepError("rendering", "Couldn't render: it took longer than 2 s")
    )

    failed = make_video(brief_id, setup.deps)

    assert (failed.status, failed.failed_step) == ("failed", "rendering")
    video = get_video_for_brief(session, brief_id)
    assert video is not None
    assert (video.status, video.failed_step, video.failure_reason) == (
        "failed",
        "rendering",
        "Couldn't render: it took longer than 2 s",
    )
    assert float(video.cost_usd or 0) == pytest.approx(0.011)  # what it had spent so far
    searches_before = len(setup.library.searches)

    assert start_video(session, brief_id, setup.work_dir).outcome == "resumed"
    progress = RecordedProgress()
    outcome = make_video(brief_id, setup.deps, progress=progress)

    assert outcome.status == "ready"
    assert progress.events == [
        ("skipped", "finding_pictures"),
        ("skipped", "voicing"),
        ("skipped", "timing"),
        ("started", "rendering"),
        ("started", "saving"),
    ]
    assert len(setup.library.searches) == searches_before  # no picture was searched again
    assert len(setup.narrator.texts) == 1  # the voice wasn't paid for twice
    assert setup.transcriber.calls == 1  # nor its transcript
    assert len(setup.mixer.calls) == 1  # the saved mix was reused
    assert setup.renderer.renders == 2


def test_a_voice_that_cant_be_transcribed_still_makes_a_roughly_timed_video(
    session: Session, setup: Setup
) -> None:
    brief_id = brief_ready_to_film(session, setup)
    setup.transcriber.fails = True

    outcome = make_video(brief_id, setup.deps)

    assert outcome.status == "ready"
    assert "Frames timed roughly: the voice couldn't be transcribed" in outcome.notes
    assert 'class="clip caption-group' not in setup.renderer.pages[0]  # rough: no captions


def test_music_that_cant_be_used_never_fails_the_video(session: Session, setup: Setup) -> None:
    brief_id = brief_ready_to_film(session, setup)
    setup.mixer.always_fails = True

    outcome = make_video(brief_id, setup.deps)

    assert outcome.status == "ready"
    assert "Loudness not adjusted: the audio couldn't be mixed" in outcome.notes
    assert 'src="assets/voice.mp3"' in setup.renderer.pages[0]
    assert outcome.saved is not None
    assert "Music:" not in outcome.saved.credits_path.read_text()


def test_a_missing_voice_is_redone_alone(session: Session, setup: Setup) -> None:
    brief_id = brief_ready_to_film(session, setup)
    setup.renderer.failures.append(VideoStepError("rendering", "Couldn't render"))
    make_video(brief_id, setup.deps)
    (setup.work_dir / brief_id / "voice.mp3").write_bytes(b"broken")  # fails its check now

    start_video(session, brief_id, setup.work_dir)
    progress = RecordedProgress()
    make_video(brief_id, setup.deps, progress=progress)

    assert progress.events[:3] == [
        ("skipped", "finding_pictures"),
        ("started", "voicing"),
        ("started", "timing"),  # a new voice: nothing timed or mixed from the old one is kept
    ]
    assert len(setup.narrator.texts) == 2
    assert setup.transcriber.calls == 2
    assert len(setup.mixer.calls) == 2


def test_an_unexpected_crash_still_releases_the_video(session: Session, setup: Setup) -> None:
    brief_id = brief_ready_to_film(session, setup)
    setup.renderer.failures.append(RuntimeError("boom"))

    outcome = make_video(brief_id, setup.deps)

    assert (outcome.status, outcome.reason) == ("failed", WENT_WRONG_REASON)
    video = get_video_for_brief(session, brief_id)
    assert video is not None
    assert (video.status, video.failed_step, video.failure_reason) == (
        "failed",
        "rendering",
        WENT_WRONG_REASON,
    )


def test_ctrl_c_marks_the_video_interrupted_at_its_step(session: Session, setup: Setup) -> None:
    brief_id = brief_ready_to_film(session, setup)
    setup.renderer.failures.append(KeyboardInterrupt())

    with pytest.raises(KeyboardInterrupt):
        make_video(brief_id, setup.deps)

    video = get_video_for_brief(session, brief_id)
    assert video is not None
    assert (video.status, video.failed_step, video.failure_reason) == (
        "failed",
        "rendering",
        VIDEO_INTERRUPTED_REASON,
    )


def test_a_stop_request_ends_it_between_steps(session: Session, setup: Setup) -> None:
    brief_id = brief_ready_to_film(session, setup)

    outcome = make_video(brief_id, setup.deps, should_stop=lambda: True)

    assert (outcome.status, outcome.reason) == ("failed", VIDEO_INTERRUPTED_REASON)
    assert setup.library.searches == []
    video = get_video_for_brief(session, brief_id)
    assert video is not None
    assert (video.failed_step, video.failure_reason) == ("finding_pictures", "Interrupted")


def test_closest_and_reused_pictures_get_a_note() -> None:
    from simone.video.make_video_job import picture_notes

    first = FramePicture(
        frame_number=1,
        file_name="frame-01.jpg",
        kind="closest_photo",
        focal_x=0.5,
        focal_y=0.5,
        credit=None,
        ai_model=None,
        search_phrases=[],
    )
    reused = first.model_copy(update={"frame_number": 2, "kind": "reused", "reused_from_frame": 1})
    assert picture_notes([first, reused]) == [
        "Frame 1: closest photo used, not a perfect fit",
        "Frame 2: nothing fitted, so frame 1's picture is shown again",
    ]
