"""The board's video job on the real test database, with the card job's services faked: it
claims a waiting video, writes its progress and cost as it goes, and records how it ended."""

from decimal import Decimal
from pathlib import Path

import pytest
import sqlalchemy as sa
from pydantic import JsonValue
from sqlmodel import Session

from agents.video.board_video_job import (
    STOP_CHECK_SECONDS,
    UNREADABLE_SCRIPT_REASON,
    BoardVideoJobDeps,
    make_board_video,
)
from core.db.connection import session_factory
from core.db.scripts_repo import finish_script, record_script_prompt_and_model
from core.db.videos_repo import (
    VIDEO_INTERRUPTED_REASON,
    VIDEO_STOPPED_REASON,
    VideoRecord,
    get_video_for_brief,
    request_video_stop,
    start_video_on_request,
)
from tests.db.test_scripts_repo import make_finished_brief
from tests.video.cards.test_make_card_video_job import (
    SCRIPT,
    TOPIC,
    Setup,
    no_credit,
    three_picks,
)


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    return Setup(tmp_path=tmp_path)


class Board:
    def __init__(self, engine: sa.Engine, setup: Setup) -> None:
        self.sessions = session_factory(engine)
        self.setup = setup
        self.stopping = False
        self.clock_reads = 0
        self.rows_seen: list[tuple[str | None, int | None, Decimal]] = []

    def brief_with_ready_script(self, script: dict[str, object] | None = None) -> str:
        with self.sessions() as session:
            brief_id = make_finished_brief(session, topic=TOPIC)
            record_script_prompt_and_model(
                session, brief_id, prompt_name="scriptwriter/why_story", prompt_version=4, model="m"
            )
            finish_script(
                session,
                brief_id,
                script=script if script is not None else SCRIPT.model_dump(mode="json"),
                storyboard_markdown="# Storyboard",
                cost_usd=0.03,
                duration_seconds=60.0,
                langfuse_trace_id=None,
            )
        return brief_id

    def clock_seconds(self) -> float:
        """A clock that jumps past the stop-check wait on every read, so every check reads the
        row (a real video takes minutes; the fakes take milliseconds)."""
        self.clock_reads += 1
        return self.clock_reads * (STOP_CHECK_SECONDS + 1)

    def queue(self, brief_id: str) -> None:
        with self.sessions() as session:
            outcome = start_video_on_request(
                session, brief_id, working_dir="/w", cost_limit_usd=3.0
            )
        assert outcome in {"queued", "requeued"}

    def run(self, brief_id: str) -> VideoRecord:
        deps = BoardVideoJobDeps(
            sessions=self.sessions,
            job_deps=self.setup.deps(),
            server_is_stopping=lambda: self.stopping,
            clock=self.clock_seconds,
        )
        make_board_video(brief_id, deps)
        return self.video(brief_id)

    def video(self, brief_id: str) -> VideoRecord:
        with self.sessions() as session:
            found = get_video_for_brief(session, brief_id)
        assert found is not None
        return found


@pytest.fixture
def board(migrated_engine: sa.Engine, session: Session, setup: Setup) -> Board:
    del session  # empties the tables before the test
    return Board(migrated_engine, setup)


def test_a_waiting_video_is_made_and_recorded_ready(board: Board) -> None:
    brief_id = board.brief_with_ready_script()
    board.queue(brief_id)
    video = board.run(brief_id)
    assert (video.status, video.failure_reason) == ("ready", None)
    assert video.video_path is not None and Path(video.video_path).is_file()
    assert video.folder_path == str(Path(video.video_path).parent)
    assert video.cost_anthropic_usd > 0 and video.cost_openrouter_usd > 0
    assert video.cost_usd == video.cost_anthropic_usd + video.cost_openrouter_usd
    assert video.credits is not None
    kinds = [entry.get("kind") for entry in video.credits if isinstance(entry, dict)]
    assert kinds == ["commons_photo", "commons_photo", "commons_photo", "voice"]


def test_progress_and_cost_are_written_while_it_runs(board: Board) -> None:
    brief_id = board.brief_with_ready_script()
    board.queue(brief_id)
    seen: list[VideoRecord] = []
    board.setup.renderer.on_render = lambda: seen.append(board.video(brief_id))
    board.run(brief_id)
    during = seen[0]
    assert (during.status, during.current_step) == ("making", "rendering")
    assert during.cost_anthropic_usd > 0  # written after each call, not only at the end


def test_a_failure_is_recorded_with_its_step_and_cost(board: Board) -> None:
    board.setup.llm.picks = [three_picks()[0], no_credit()]
    brief_id = board.brief_with_ready_script()
    board.queue(brief_id)
    video = board.run(brief_id)
    assert (video.status, video.failed_step) == ("failed", "making_pictures")
    assert video.failure_reason is not None
    assert video.cost_anthropic_usd > 0


def test_a_retry_continues_where_it_stopped(board: Board) -> None:
    board.setup.llm.picks = [three_picks()[0], no_credit()]
    brief_id = board.brief_with_ready_script()
    board.queue(brief_id)
    first = board.run(brief_id)
    board.setup.llm.picks = three_picks()[1:]
    board.queue(brief_id)  # Retry
    second = board.run(brief_id)
    assert second.status == "ready", second.failure_reason
    assert second.cost_anthropic_usd > first.cost_anthropic_usd
    assert board.setup.commons.searches.count("dam power station") == 1  # kept from the first


def test_a_server_shutdown_marks_it_interrupted(board: Board) -> None:
    brief_id = board.brief_with_ready_script()
    board.queue(brief_id)
    board.stopping = True
    video = board.run(brief_id)
    assert (video.status, video.failure_reason, video.failed_step) == (
        "failed",
        VIDEO_INTERRUPTED_REASON,
        "voicing",
    )


def test_the_owners_stop_is_recorded_as_video_stopped(board: Board) -> None:
    brief_id = board.brief_with_ready_script()
    board.queue(brief_id)

    def press_stop() -> None:
        with board.sessions() as session:
            assert request_video_stop(session, brief_id) == "stopping"

    board.setup.renderer.on_render = press_stop
    video = board.run(brief_id)
    assert (video.status, video.failure_reason) == ("failed", VIDEO_STOPPED_REASON)
    assert video.video_path is None


def test_a_video_no_longer_waiting_is_left_alone(board: Board) -> None:
    brief_id = board.brief_with_ready_script()
    board.queue(brief_id)
    with board.sessions() as session:
        session.execute(
            sa.text(
                "UPDATE videos SET status = 'failed', failed_step = 'voicing', "
                "failure_reason = 'Stopped', finished_at = now() WHERE brief_id = :id"
            ),
            {"id": brief_id},
        )
        session.commit()
    video = board.run(brief_id)
    assert (video.status, video.failure_reason) == ("failed", "Stopped")
    assert board.setup.narrator.texts == []


def test_an_unreadable_script_fails_plainly(board: Board) -> None:
    brief_id = board.brief_with_ready_script(script={"frames": "not a list"})
    board.queue(brief_id)
    video = board.run(brief_id)
    assert (video.status, video.failure_reason) == ("failed", UNREADABLE_SCRIPT_REASON)


def test_text_of_json_lists_every_piece_of_text_one_per_line() -> None:
    from agents.video.board_video_job import text_of_json

    claims: list[JsonValue] = [{"text": "Dams hold water."}, {"text": "Turbines spin."}]
    brief: JsonValue = {"claims": claims, "n": 2, "x": None}
    assert text_of_json(brief) == "Dams hold water.\nTurbines spin.\n2\n"
