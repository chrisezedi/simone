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
from simone.video.start_video import start_video
from simone.video.video_steps import VideoStep, VideoStepError
from tests.db.test_scripts_repo import make_finished_brief
from tests.scriptwriter.test_write_script import make_script
from tests.video.test_finding_pictures import (
    GOOD_PICTURE,
    FakeChooser,
    FakeLibrary,
    FakePictureMaker,
    fits,
    photo,
)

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


@dataclass
class FakeRenderer:
    failures: list[BaseException] = field(default_factory=list)
    renders: int = 0

    def render(self, project_dir: Path, output_path: Path, should_stop: object) -> None:
        self.renders += 1
        assert (project_dir / "index.html").is_file()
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
    work_dir: Path
    videos_dir: Path


@pytest.fixture
def setup(session: Session, migrated_engine: sa.Engine, tmp_path: Path) -> Setup:
    library = FakeLibrary({"cat pushing glass": [photo("a"), photo("b")]})
    narrator = FakeNarrator()
    renderer = FakeRenderer()
    tools = VideoAgentTools(
        pictures=PictureFindingTools(
            library=library,
            chooser=FakeChooser(fits()),
            picture_maker=FakePictureMaker([GOOD_PICTURE] * 4),
            ai_picture_model="google/gemini-nano-banana-2.1",
            probe=fake_probe,
        ),
        narrator=narrator,
        renderer=renderer,
        probe=fake_probe,
    )
    deps = VideoJobDeps(
        sessions=session_factory(migrated_engine),
        tools=tools,
        tracer=NoopVideoTracer(),
        voice=VIDEO_VOICE,
        videos_dir=tmp_path / "Simone Videos",
        today=lambda: date(2026, 12, 3),
    )
    return Setup(deps, library, narrator, renderer, tmp_path / "work", tmp_path / "Simone Videos")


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
    assert video.notes == ["Frames timed roughly"]
    assert float(video.cost_usd or 0) == pytest.approx(0.01)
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
    assert float(video.cost_usd or 0) == pytest.approx(0.01)  # what it had spent so far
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
    assert setup.renderer.renders == 2


def test_a_missing_voice_is_redone_alone(session: Session, setup: Setup) -> None:
    brief_id = brief_ready_to_film(session, setup)
    setup.renderer.failures.append(VideoStepError("rendering", "Couldn't render"))
    make_video(brief_id, setup.deps)
    (setup.work_dir / brief_id / "voice.mp3").write_bytes(b"broken")  # fails its check now

    start_video(session, brief_id, setup.work_dir)
    progress = RecordedProgress()
    make_video(brief_id, setup.deps, progress=progress)

    assert progress.events[:2] == [("skipped", "finding_pictures"), ("started", "voicing")]
    assert len(setup.narrator.texts) == 2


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
