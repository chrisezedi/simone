"""The make_video command: its refusals and exit codes, a full run and a resume, on the real
test database with every outside service faked."""

from dataclasses import replace
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlmodel import Session

from simone.config import Settings
from simone.db.connection import session_factory
from simone.db.videos_repo import fail_video, get_video_for_brief
from simone.video.make_video_command import MakeVideoConnections, main
from simone.video.video_steps import VideoStepError
from simone.video.video_tools_check import VideoToolCheck
from tests.db.test_scripts_repo import make_finished_brief
from tests.llm.test_client import settings as base_settings
from tests.video.test_make_video_job import Setup, brief_ready_to_film, finish_the_script
from tests.video.test_make_video_job import setup as setup  # the fixture, shared

TOOLS_OK = [VideoToolCheck("Node", True, "v24.14.0", "brew install node")]


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return replace(
        base_settings(), videos_dir=tmp_path / "Simone Videos", video_work_dir=tmp_path / "work"
    )


def run(
    argv: list[str],
    settings: Settings,
    setup: Setup,
    migrated_engine: sa.Engine,
    tools: list[VideoToolCheck] = TOOLS_OK,
) -> tuple[int, list[str]]:
    printed: list[str] = []
    connections = MakeVideoConnections(
        sessions=session_factory(migrated_engine),
        job_deps=setup.deps,
        send_pending_traces_to_langfuse=lambda: None,
    )
    exit_code = main(
        argv,
        load_settings=lambda: settings,
        check_tools=lambda _: tools,
        connect=lambda _: connections,
        print_line=printed.append,
    )
    return exit_code, printed


def test_no_brief_id_is_bad_input(
    settings: Settings, setup: Setup, migrated_engine: sa.Engine
) -> None:
    exit_code, _ = run([], settings, setup, migrated_engine)
    assert exit_code == 2


def test_help_exits_0(settings: Settings, setup: Setup, migrated_engine: sa.Engine) -> None:
    exit_code, _ = run(["--help"], settings, setup, migrated_engine)
    assert exit_code == 0


def test_missing_tools_are_listed_with_how_to_install_them(
    settings: Settings, setup: Setup, migrated_engine: sa.Engine
) -> None:
    missing = [
        VideoToolCheck("Node", True, "v24.14.0", "brew install node"),
        VideoToolCheck("FFmpeg", False, "not installed", "brew install ffmpeg"),
    ]
    exit_code, printed = run(["b_x"], settings, setup, migrated_engine, tools=missing)
    assert exit_code == 2
    assert "  ✓ Node: v24.14.0" in printed
    assert "  ✗ FFmpeg: not installed. To fix: brew install ffmpeg" in printed


def test_a_brief_with_no_ready_script_is_refused(
    session: Session, settings: Settings, setup: Setup, migrated_engine: sa.Engine
) -> None:
    brief_id = make_finished_brief(session)
    exit_code, printed = run([brief_id], settings, setup, migrated_engine)
    assert exit_code == 2
    assert printed[-1].startswith("This brief has no ready script yet")


def test_an_unknown_brief_is_refused(
    settings: Settings, setup: Setup, migrated_engine: sa.Engine
) -> None:
    exit_code, printed = run(["b_missing"], settings, setup, migrated_engine)
    assert (exit_code, printed[-1]) == (2, "There is no brief with the id b_missing.")


def test_a_video_is_made_then_a_second_one_is_refused(
    session: Session, settings: Settings, setup: Setup, migrated_engine: sa.Engine
) -> None:
    brief_id = make_finished_brief(session, topic="Airplane mode")
    finish_the_script(session, brief_id)
    settings = replace(settings, video_work_dir=setup.work_dir, videos_dir=setup.videos_dir)

    exit_code, printed = run([brief_id], settings, setup, migrated_engine)

    assert exit_code == 0
    assert printed[2] == f'Making a video of "Airplane mode" (brief {brief_id})'
    assert "Step 1 of 5: Finding pictures" in printed
    assert "  Frame 1 of 2: real photo" in printed
    assert any(line.startswith("Done: ") for line in printed)
    assert "  Pictures: 2 real photos, 0 AI pictures, 0 closest photos" in printed

    again, printed_again = run([brief_id], settings, setup, migrated_engine)
    assert again == 2
    assert printed_again[-1].startswith("This brief already has a video: ")


def test_a_failed_video_exits_1_and_running_again_resumes(
    session: Session, settings: Settings, setup: Setup, migrated_engine: sa.Engine
) -> None:
    brief_id = brief_ready_to_film(session, setup)
    with session_factory(migrated_engine)() as db:
        fail_video(db, brief_id, reason="Interrupted")  # as if the first run was stopped
    setup.renderer.failures.append(VideoStepError("rendering", "Couldn't render: boom"))
    settings = replace(settings, video_work_dir=setup.work_dir, videos_dir=setup.videos_dir)

    exit_code, printed = run([brief_id], settings, setup, migrated_engine)
    assert exit_code == 1
    assert "Couldn't make the video at step 4 of 5 (Rendering): Couldn't render: boom" in printed
    assert printed[-1] == "Run the same command again to pick up where it stopped."

    exit_code, printed = run([brief_id], settings, setup, migrated_engine)
    assert exit_code == 0
    assert printed[2].startswith('Picking up the video of "Airplane mode" at Rendering')
    assert "Step 1 of 5: Finding pictures (already done)" in printed
    video = get_video_for_brief(session, brief_id)
    assert video is not None
    assert video.status == "ready"
