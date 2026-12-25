"""The board's videos through the API, on the real test database with the video job faked:
Make video queues a video in the lane, the card follows it, and the server sweeps what it can't
finish."""

import os
import threading
from collections.abc import Callable, Iterator
from decimal import Decimal
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from core.api.app import NO_COVER_PICTURE
from core.api.show_in_folder import (
    CANNOT_OPEN_VIDEO_FILE,
    FINDER_FAILED,
    MOVED_OR_DELETED,
    NOT_ON_A_MAC,
    RevealFailedError,
)
from core.db.videos_repo import (
    VIDEO_INTERRUPTED_REASON,
    VIDEO_STOPPED_REASON,
    claim_waiting_video,
    fail_video,
    finish_video,
    get_video_for_brief,
    record_chapters,
    record_video_step,
    video_should_stop,
)
from tests.api.test_board_scripts_api import Engine
from tests.api.test_briefs_api import client_for, wait_until

FFMPEG_MISSING = "The video tools aren't ready (FFmpeg: brew install ffmpeg)"


@pytest.fixture
def db(session: object, migrated_engine: sa.Engine) -> Engine:
    return Engine(migrated_engine)


def brief_with_ready_script(db: Engine) -> str:
    brief_id = db.finished_brief()
    db.finish_script(brief_id)
    return brief_id


class FakeVideoJob:
    """Claims the video and holds it at "Writing chapter 3 of 6" until released, then saves it
    (or fails it, when ``fails`` is set)."""

    def __init__(self, db: Engine, tmp_path: Path) -> None:
        self.db = db
        self.tmp_path = tmp_path
        self.started: list[str] = []
        self.release = threading.Event()
        self.fails = False
        self.stops_when_asked = False  # ends "Video stopped" when the owner pressed Stop

    def __call__(self, brief_id: str, server_is_stopping: Callable[[], bool]) -> None:
        with self.db.sessions() as session:
            if not claim_waiting_video(session, brief_id):
                return
            self.started.append(brief_id)
            record_video_step(session, brief_id, "writing_chapters")
            record_chapters(session, brief_id, done=2, count=6)
        while not self.release.is_set() and not server_is_stopping():
            self.release.wait(0.01)
        with self.db.sessions() as session:
            if server_is_stopping():
                fail_video(session, brief_id, reason=VIDEO_INTERRUPTED_REASON)
            elif self.stops_when_asked and video_should_stop(session, brief_id):
                fail_video(session, brief_id, reason=VIDEO_STOPPED_REASON)
            elif self.fails:
                fail_video(
                    session, brief_id, reason="Cost limit reached ($3.02 spent)",
                    anthropic_usd=2.9, openrouter_usd=0.12,
                )  # fmt: skip
            else:
                video = self.tmp_path / f"{brief_id}.mp4"
                video.write_bytes(b"mp4")
                finish_video(
                    session, brief_id, folder_path=str(self.tmp_path), video_path=str(video),
                    credits=[{"kind": "voice", "text": "AI narration (Qwen)"}], notes=[],
                    part_names=["Piston"],
                    anthropic_usd=1.2, openrouter_usd=0.1, render_seconds=30.0,
                    file_bytes=3, langfuse_trace_id=None,
                )  # fmt: skip


@pytest.fixture
def job(db: Engine, tmp_path: Path) -> FakeVideoJob:
    return FakeVideoJob(db, tmp_path)


@pytest.fixture
def client(db: Engine, migrated_engine: sa.Engine, job: FakeVideoJob) -> Iterator[TestClient]:
    with client_for(migrated_engine, video_job=job) as test_client:
        yield test_client
        job.release.set()


def card(client: TestClient, brief_id: str) -> dict[str, object]:
    body: dict[str, object] = client.get(f"/briefs/{brief_id}").json()["card"]
    return body


class TestMakeVideo:
    def test_make_video_queues_it_and_the_card_follows_it(
        self, client: TestClient, db: Engine, job: FakeVideoJob
    ) -> None:
        brief_id = brief_with_ready_script(db)
        assert card(client, brief_id)["state"] == "script_ready"
        response = client.post(f"/briefs/{brief_id}/video")
        assert response.status_code == 202
        assert response.json() == {"id": brief_id, "video_status": "waiting"}
        assert wait_until(lambda: job.started == [brief_id])
        making = client.get(f"/briefs/{brief_id}").json()
        assert making["card"]["state"] == "making_video"
        assert making["card"]["column"] == "script_ready"
        assert making["card"]["step"] == {
            "number": 4,
            "total": 7,
            "label": "Writing chapter 3 of 6",
        }
        assert making["video"]["status"] == "making"
        assert making["video"]["style"] == "editorial"
        with db.sessions() as session:
            queued = get_video_for_brief(session, brief_id)
        assert queued is not None
        assert queued.working_dir.endswith(f"/editorial/{brief_id}")  # the card job's folder
        job.release.set()
        assert wait_until(lambda: card(client, brief_id)["state"] == "video_ready")
        ready = client.get(f"/briefs/{brief_id}").json()
        assert ready["card"]["column"] == "video_ready"
        assert ready["video"]["file_present"] is True
        assert ready["video"]["file_state"] == "ready"

    def test_a_second_video_waits_its_turn(
        self, client: TestClient, db: Engine, job: FakeVideoJob
    ) -> None:
        first, second = brief_with_ready_script(db), brief_with_ready_script(db)
        client.post(f"/briefs/{first}/video")
        assert wait_until(lambda: job.started == [first])
        assert client.post(f"/briefs/{second}/video").status_code == 202
        assert card(client, second)["state"] == "waiting_for_video"
        active = client.get("/briefs", params={"active": "true"}).json()["items"]
        assert {item["id"] for item in active} >= {first, second}
        job.release.set()
        assert wait_until(lambda: job.started == [first, second])

    def test_a_failed_video_is_continued_with_more_allowed(
        self, client: TestClient, db: Engine, job: FakeVideoJob
    ) -> None:
        brief_id = brief_with_ready_script(db)
        job.fails = True
        job.release.set()
        client.post(f"/briefs/{brief_id}/video")
        assert wait_until(lambda: card(client, brief_id)["state"] == "video_failed")
        assert card(client, brief_id)["reason"] == "Cost limit reached ($3.02 spent)"
        job.fails = False
        assert client.post(f"/briefs/{brief_id}/video").status_code == 202
        assert wait_until(lambda: card(client, brief_id)["state"] == "video_ready")
        with db.sessions() as session:
            video = get_video_for_brief(session, brief_id)
        assert video is not None
        assert video.cost_limit_usd == Decimal("7.0200")  # what it spent, plus $4

    @pytest.mark.parametrize(
        ("make", "status", "message"),
        [
            (lambda db: "b_missing", 404, "not found"),
            (lambda db: db.finished_brief(), 409, "This brief has no ready script yet"),
            (
                lambda db: db.finished_brief(origin="experiment"),
                409,
                "This brief came from an experiment; it isn't on the board",
            ),
        ],
    )
    def test_refusals_are_plain(
        self,
        client: TestClient,
        db: Engine,
        make: Callable[[Engine], str],
        status: int,
        message: str,
    ) -> None:
        response = client.post(f"/briefs/{make(db)}/video")
        assert (response.status_code, response.json()) == (status, {"error": message})

    def test_asking_twice_or_after_it_is_made_is_refused(
        self, client: TestClient, db: Engine, job: FakeVideoJob
    ) -> None:
        brief_id = brief_with_ready_script(db)
        client.post(f"/briefs/{brief_id}/video")
        again = client.post(f"/briefs/{brief_id}/video")
        assert (again.status_code, again.json()["error"]) == (
            409,
            "This brief's video is already waiting or being made",
        )
        job.release.set()
        assert wait_until(lambda: card(client, brief_id)["state"] == "video_ready")
        made = client.post(f"/briefs/{brief_id}/video")
        assert (made.status_code, made.json()["error"]) == (409, "This brief already has a video")

    def test_a_moved_video_shows_as_missing(
        self, client: TestClient, db: Engine, job: FakeVideoJob, tmp_path: Path
    ) -> None:
        brief_id = brief_with_ready_script(db)
        job.release.set()
        client.post(f"/briefs/{brief_id}/video")
        assert wait_until(lambda: card(client, brief_id)["state"] == "video_ready")
        (tmp_path / f"{brief_id}.mp4").unlink()
        moved = client.get(f"/briefs/{brief_id}").json()
        assert (moved["card"]["state"], moved["card"]["column"]) == ("video_missing", "video_ready")
        assert moved["video"]["file_present"] is False
        assert moved["video"]["file_state"] == "missing"


class TestVideoServer:
    def test_a_server_that_cant_make_videos_says_so(
        self, db: Engine, migrated_engine: sa.Engine
    ) -> None:
        brief_id = brief_with_ready_script(db)
        with client_for(migrated_engine) as client:
            response = client.post(f"/briefs/{brief_id}/video")
        assert response.status_code == 503

    def test_missing_video_tools_are_named(
        self, db: Engine, migrated_engine: sa.Engine, job: FakeVideoJob
    ) -> None:
        brief_id = brief_with_ready_script(db)
        with client_for(
            migrated_engine,
            video_job=job,
            video_tools_problem=lambda: (
                "The video tools aren't ready (FFmpeg: brew install ffmpeg)"
            ),
        ) as client:
            response = client.post(f"/briefs/{brief_id}/video")
        assert (response.status_code, response.json()["error"]) == (503, FFMPEG_MISSING)
        with db.sessions() as session:
            assert get_video_for_brief(session, brief_id) is None

    def test_the_video_tools_are_checked_once_at_startup(
        self, db: Engine, migrated_engine: sa.Engine, job: FakeVideoJob
    ) -> None:
        checked = threading.Event()

        def tools_problem() -> str | None:
            checked.set()
            return None

        with client_for(migrated_engine, video_job=job, video_tools_problem=tools_problem):
            assert checked.wait(timeout=5)

    def test_shutdown_interrupts_the_running_and_waiting_videos(
        self, db: Engine, migrated_engine: sa.Engine, job: FakeVideoJob
    ) -> None:
        first, second = brief_with_ready_script(db), brief_with_ready_script(db)
        with client_for(migrated_engine, video_job=job) as client:
            client.post(f"/briefs/{first}/video")
            assert wait_until(lambda: job.started == [first])
            client.post(f"/briefs/{second}/video")
        with db.sessions() as session:
            videos = [get_video_for_brief(session, b) for b in (first, second)]
        assert [(v.status, v.failure_reason) for v in videos if v is not None] == [
            ("failed", VIDEO_INTERRUPTED_REASON),
            ("failed", VIDEO_INTERRUPTED_REASON),
        ]

    def test_an_old_photo_video_is_on_the_video_ready_column(
        self, client: TestClient, db: Engine, tmp_path: Path
    ) -> None:
        brief_id = brief_with_ready_script(db)
        video = tmp_path / "old.mp4"
        video.write_bytes(b"mp4")
        with db.sessions() as session:
            session.execute(
                sa.text(
                    "INSERT INTO videos (brief_id, script_id, status, style, working_dir, "
                    "folder_path, video_path, credits, cost_usd, cost_openrouter_usd, "
                    "finished_at) SELECT :id, id, 'ready', 'photo', '/w', :folder, :video, "
                    "'[]', 0.4, 0.4, now() FROM scripts WHERE brief_id = :id"
                ),
                {"id": brief_id, "folder": str(tmp_path), "video": str(video)},
            )
            session.commit()
        body = client.get(f"/briefs/{brief_id}").json()
        assert (body["card"]["state"], body["card"]["column"]) == ("video_ready", "video_ready")
        assert body["video"]["style"] == "photo"


class TestWatchVideo:
    """Feature 6: the panel's player, cost, credits, part names and Show in folder."""

    def made_video(self, client: TestClient, db: Engine, job: FakeVideoJob) -> str:
        brief_id = brief_with_ready_script(db)
        job.release.set()
        client.post(f"/briefs/{brief_id}/video")
        assert wait_until(lambda: card(client, brief_id)["state"] == "video_ready")
        return brief_id

    def test_a_made_video_has_its_costs_credits_notes_and_part_names(
        self, client: TestClient, db: Engine, job: FakeVideoJob
    ) -> None:
        brief_id = self.made_video(client, db, job)
        video = client.get(f"/briefs/{brief_id}").json()["video"]
        assert (
            video["cost_usd"],
            video["cost_anthropic_usd"],
            video["cost_openrouter_usd"],
            video["cost_limit_usd"],
        ) == (1.3, 1.2, 0.1, 4.0)
        assert video["credits"] == [
            {"text": "AI narration (Qwen)", "source_url": None, "licence_url": None}
        ]
        assert video["notes"] == []
        assert video["part_names"] == ["Piston"]
        assert video["can_show_in_folder"] is True

    def test_the_file_is_served_from_its_recorded_path_with_range_requests(
        self, client: TestClient, db: Engine, job: FakeVideoJob
    ) -> None:
        brief_id = self.made_video(client, db, job)
        whole = client.get(f"/briefs/{brief_id}/video/file")
        assert (whole.status_code, whole.content) == (200, b"mp4")
        assert whole.headers["content-type"] == "video/mp4"
        part = client.get(f"/briefs/{brief_id}/video/file", headers={"Range": "bytes=0-1"})
        assert (part.status_code, part.content) == (206, b"mp")

    def test_download_sends_the_file_as_an_attachment_named_after_the_topic(
        self, client: TestClient, db: Engine, job: FakeVideoJob
    ) -> None:
        brief_id = self.made_video(client, db, job)
        download = client.get(f"/briefs/{brief_id}/video/file", params={"download": "true"})
        assert (download.status_code, download.content) == (200, b"mp4")
        disposition = download.headers["content-disposition"]
        assert disposition.startswith("attachment;")
        assert ".mp4" in disposition
        played = client.get(f"/briefs/{brief_id}/video/file")
        assert "content-disposition" not in played.headers

    @pytest.mark.skipif(os.geteuid() == 0, reason="root can open any file")
    def test_a_file_that_cannot_be_opened_is_a_plain_409_and_the_panel_says_so(
        self, client: TestClient, db: Engine, job: FakeVideoJob, tmp_path: Path
    ) -> None:
        # Like the videos macOS blocks: the file is there but the server may not read it.
        brief_id = self.made_video(client, db, job)
        blocked = tmp_path / f"{brief_id}.mp4"
        blocked.chmod(0o000)
        try:
            response = client.get(f"/briefs/{brief_id}/video/file")
            assert (response.status_code, response.json()) == (
                409,
                {"error": CANNOT_OPEN_VIDEO_FILE},
            )
            brief = client.get(f"/briefs/{brief_id}").json()
            assert brief["card"]["state"] == "video_missing"
            assert brief["video"]["file_state"] == "cannot_open"
            assert brief["video"]["file_present"] is False
        finally:
            blocked.chmod(0o644)

    def test_a_missing_file_or_no_video_is_a_plain_404(
        self, client: TestClient, db: Engine, job: FakeVideoJob, tmp_path: Path
    ) -> None:
        brief_id = self.made_video(client, db, job)
        (tmp_path / f"{brief_id}.mp4").unlink()
        gone = client.get(f"/briefs/{brief_id}/video/file")
        assert (gone.status_code, gone.json()) == (404, {"error": MOVED_OR_DELETED})
        no_video = client.get(f"/briefs/{brief_with_ready_script(db)}/video/file")
        assert no_video.status_code == 404

    def test_the_cover_is_a_jpeg_the_browser_may_keep(
        self, client: TestClient, db: Engine, job: FakeVideoJob, tmp_path: Path
    ) -> None:
        brief_id = self.made_video(client, db, job)
        (tmp_path / f"{brief_id} cover.jpg").write_bytes(b"jpeg")
        cover = client.get(f"/briefs/{brief_id}/video/cover")
        assert (cover.status_code, cover.content) == (200, b"jpeg")
        assert cover.headers["content-type"] == "image/jpeg"
        assert cover.headers["cache-control"] == "private, max-age=3600"

    def test_no_cover_without_a_video_that_plays_is_a_plain_404(
        self, client: TestClient, db: Engine, job: FakeVideoJob, tmp_path: Path
    ) -> None:
        brief_id = self.made_video(client, db, job)
        not_a_real_video = client.get(f"/briefs/{brief_id}/video/cover")
        assert (not_a_real_video.status_code, not_a_real_video.json()) == (
            404,
            {"error": NO_COVER_PICTURE},
        )
        (tmp_path / f"{brief_id}.mp4").unlink()
        assert client.get(f"/briefs/{brief_id}/video/cover").status_code == 404
        no_video = client.get(f"/briefs/{brief_with_ready_script(db)}/video/cover")
        assert no_video.status_code == 404

    def test_show_in_folder_reveals_the_recorded_path(
        self, db: Engine, migrated_engine: sa.Engine, job: FakeVideoJob, tmp_path: Path
    ) -> None:
        revealed: list[Path] = []
        with client_for(migrated_engine, video_job=job, reveal_in_folder=revealed.append) as client:
            brief_id = self.made_video(client, db, job)
            response = client.post(f"/briefs/{brief_id}/video/show-in-folder")
            assert response.status_code == 204
            assert revealed == [tmp_path / f"{brief_id}.mp4"]
            (tmp_path / f"{brief_id}.mp4").unlink()
            gone = client.post(f"/briefs/{brief_id}/video/show-in-folder")
            assert gone.status_code == 404
            assert revealed == [tmp_path / f"{brief_id}.mp4"]

    def test_show_in_folder_says_why_it_cant(
        self, db: Engine, migrated_engine: sa.Engine, job: FakeVideoJob
    ) -> None:
        def finder_fails(path: Path) -> None:
            raise RevealFailedError("open exited with 1")

        with client_for(migrated_engine, video_job=job, can_show_in_folder=False) as client:
            brief_id = self.made_video(client, db, job)
            assert client.get(f"/briefs/{brief_id}").json()["video"]["can_show_in_folder"] is False
            off_a_mac = client.post(f"/briefs/{brief_id}/video/show-in-folder")
            assert (off_a_mac.status_code, off_a_mac.json()) == (409, {"error": NOT_ON_A_MAC})
        with client_for(migrated_engine, video_job=job, reveal_in_folder=finder_fails) as client:
            failed = client.post(f"/briefs/{brief_id}/video/show-in-folder")
            assert (failed.status_code, failed.json()) == (500, {"error": FINDER_FAILED})


class TestStopAndRetry:
    """Feature 7: Stop while waiting or being made, then Retry with $3 more."""

    def test_a_waiting_video_stops_at_once(
        self, client: TestClient, db: Engine, job: FakeVideoJob
    ) -> None:
        first, second = brief_with_ready_script(db), brief_with_ready_script(db)
        client.post(f"/briefs/{first}/video")
        assert wait_until(lambda: job.started == [first])
        client.post(f"/briefs/{second}/video")
        response = client.post(f"/briefs/{second}/video/stop")
        assert (response.status_code, response.json()) == (
            202,
            {"id": second, "video_status": "failed"},
        )
        stopped = card(client, second)
        assert (stopped["state"], stopped["reason"]) == ("video_failed", VIDEO_STOPPED_REASON)
        job.release.set()
        assert wait_until(lambda: card(client, first)["state"] == "video_ready")
        assert job.started == [first]  # the stopped one never started

    def test_a_video_being_made_shows_stopping_then_stopped(
        self, client: TestClient, db: Engine, job: FakeVideoJob
    ) -> None:
        brief_id = brief_with_ready_script(db)
        job.stops_when_asked = True
        client.post(f"/briefs/{brief_id}/video")
        assert wait_until(lambda: job.started == [brief_id])
        response = client.post(f"/briefs/{brief_id}/video/stop")
        assert (response.status_code, response.json()["video_status"]) == (202, "making")
        assert card(client, brief_id)["state"] == "stopping_video"
        job.release.set()
        assert wait_until(lambda: card(client, brief_id)["state"] == "video_failed")
        assert card(client, brief_id)["reason"] == VIDEO_STOPPED_REASON

    def test_retry_continues_a_stopped_video(
        self, client: TestClient, db: Engine, job: FakeVideoJob
    ) -> None:
        brief_id = brief_with_ready_script(db)
        job.stops_when_asked = True
        client.post(f"/briefs/{brief_id}/video")
        assert wait_until(lambda: job.started == [brief_id])
        client.post(f"/briefs/{brief_id}/video/stop")
        job.release.set()
        assert wait_until(lambda: card(client, brief_id)["state"] == "video_failed")
        assert client.post(f"/briefs/{brief_id}/video").status_code == 202
        assert wait_until(lambda: card(client, brief_id)["state"] == "video_ready")
        assert job.started == [brief_id, brief_id]

    def test_only_a_waiting_or_making_video_can_be_stopped(
        self, client: TestClient, db: Engine
    ) -> None:
        no_video = client.post(f"/briefs/{brief_with_ready_script(db)}/video/stop")
        assert (no_video.status_code, no_video.json()) == (
            409,
            {"error": "This brief's video isn't waiting or being made"},
        )
        missing = client.post("/briefs/b_missing/video/stop")
        assert (missing.status_code, missing.json()) == (404, {"error": "not found"})
