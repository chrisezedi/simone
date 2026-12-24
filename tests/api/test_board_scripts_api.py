"""Scripts on the board, through the API: written automatically after a passed board brief, or on
request ("Write script" and Retry), against the real test database with injected jobs."""

import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

import core.api.app
from core.db.briefs_repo import (
    Origin,
    complete_brief,
    create_running_brief,
    finish_brief,
    get_brief,
)
from core.db.connection import session_factory
from core.db.scripts_repo import (
    SCRIPT_INTERRUPTED_REASON,
    ScriptRecord,
    fail_script,
    finish_script,
    get_script_for_brief,
    record_script_prompt_and_model,
)
from core.db.videos_repo import (
    VIDEO_INTERRUPTED_REASON,
    claim_waiting_video,
    get_script_to_film,
    get_video_for_brief,
    record_video_step,
    start_video_on_request,
)
from tests.api.test_briefs_api import PINS, client_for, wait_until
from tests.db.test_briefs_repo import make_brief
from tests.scriptwriter.test_write_script import make_script


class Engine:
    """Small helpers on the migrated test database."""

    def __init__(self, engine: sa.Engine) -> None:
        self.sessions = session_factory(engine)

    def finished_brief(
        self, *, origin: Origin = "api", passed: bool = True, with_script_row: bool = True
    ) -> str:
        with self.sessions() as db:
            brief_id = create_running_brief(db, topic="why cats", origin=origin, forced=False)
            complete_brief(
                db, brief_id, brief=make_brief(), passed=passed, verdicts=[],
                rulebook_version=1, pins=PINS,
            )  # fmt: skip
            if not with_script_row:  # as an older brief, saved before scripts existed
                db.execute(sa.text("DELETE FROM scripts WHERE brief_id = :id"), {"id": brief_id})
                db.commit()
        return brief_id

    def running_brief(self) -> str:
        with self.sessions() as db:
            return create_running_brief(db, topic="t", origin="api", forced=False)

    def script(self, brief_id: str) -> ScriptRecord | None:
        with self.sessions() as db:
            return get_script_for_brief(db, brief_id)

    def finish_script(self, brief_id: str) -> None:
        with self.sessions() as db:
            record_script_prompt_and_model(
                db,
                brief_id,
                prompt_name="scriptwriter/why_story",
                prompt_version=5,
                model="openai/m",
            )
            finish_script(
                db, brief_id, script=make_script().model_dump(mode="json"),
                storyboard_markdown="md", cost_usd=0.03, duration_seconds=9.0,
                langfuse_trace_id="t",
            )  # fmt: skip

    def fail_script(self, brief_id: str, reason: str = "The writing model took too long") -> None:
        with self.sessions() as db:
            fail_script(db, brief_id, reason=reason)


@pytest.fixture
def db(session: object, migrated_engine: sa.Engine) -> Engine:
    return Engine(migrated_engine)


@pytest.fixture
def client(db: Engine, migrated_engine: sa.Engine) -> Iterator[TestClient]:
    with client_for(migrated_engine) as test_client:
        yield test_client


class TestWriteScriptOnRequest:
    def test_an_older_passed_brief_gets_its_script_written(
        self, db: Engine, migrated_engine: sa.Engine
    ) -> None:
        brief_id = db.finished_brief(with_script_row=False)
        written: list[str] = []

        def script_writer(requested: str) -> None:
            written.append(requested)
            db.finish_script(requested)

        with client_for(migrated_engine, script_writer=script_writer) as client:
            before = client.get(f"/briefs/{brief_id}").json()["card"]["state"]
            response = client.post(f"/briefs/{brief_id}/script")
            assert response.status_code == 202
            assert response.json() == {"id": brief_id, "script_status": "writing"}
            assert wait_until(lambda: written == [brief_id])
            assert wait_until(
                lambda: client.get(f"/briefs/{brief_id}").json()["card"]["state"] == "script_ready"
            )
            card = client.get(f"/briefs/{brief_id}").json()["card"]
        assert before == "ready"
        assert card["column"] == "script_ready"

    def test_unknown_brief_is_404(self, client: TestClient) -> None:
        response = client.post("/briefs/b_missing/script")
        assert response.status_code == 404
        assert response.json() == {"error": "not found"}

    @pytest.mark.parametrize(
        ("kind", "message"),
        [
            ("experiment", "This brief came from an experiment; it isn't on the board"),
            ("running", "This brief's research isn't finished"),
            ("not_passed", "This brief didn't pass its checks, so it can't get a script"),
            ("writing", "A script is already being written for this brief"),
            ("written", "This brief already has a script"),
        ],
    )
    def test_refusals_are_409_with_a_plain_message(
        self, db: Engine, client: TestClient, kind: str, message: str
    ) -> None:
        if kind == "experiment":
            brief_id = db.finished_brief(origin="experiment")
        elif kind == "running":
            brief_id = db.running_brief()
        elif kind == "not_passed":
            brief_id = db.finished_brief(passed=False)
        elif kind == "writing":
            brief_id = db.finished_brief()
        else:
            brief_id = db.finished_brief()
            db.finish_script(brief_id)

        response = client.post(f"/briefs/{brief_id}/script")

        assert response.status_code == 409
        assert response.json() == {"error": message}

    def test_retry_after_a_failed_script(self, db: Engine, migrated_engine: sa.Engine) -> None:
        brief_id = db.finished_brief()
        db.fail_script(brief_id)
        written: list[str] = []

        with client_for(migrated_engine, script_writer=written.append) as client:
            failed_card = client.get(f"/briefs/{brief_id}").json()["card"]
            response = client.post(f"/briefs/{brief_id}/script")
            assert wait_until(lambda: written == [brief_id])
            writing_card = client.get(f"/briefs/{brief_id}").json()["card"]
        assert (failed_card["state"], failed_card["reason"]) == (
            "script_failed", "The writing model took too long",
        )  # fmt: skip
        assert response.status_code == 202
        assert (writing_card["state"], writing_card["column"]) == ("writing_script", "brief_ready")

    def test_submit_during_shutdown_is_503_and_fails_only_the_script(
        self, db: Engine, migrated_engine: sa.Engine, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        brief_id = db.finished_brief(with_script_row=False)

        def refuse(*args: object, **kwargs: object) -> object:
            raise RuntimeError("cannot schedule new futures after shutdown")

        with client_for(migrated_engine) as client:
            monkeypatch.setattr(ThreadPoolExecutor, "submit", refuse)
            response = client.post(f"/briefs/{brief_id}/script")
        assert response.status_code == 503
        assert response.json() == {"error": "server is shutting down"}
        script = db.script(brief_id)
        assert script is not None
        assert (script.status, script.failure_reason) == ("failed", SCRIPT_INTERRUPTED_REASON)
        with db.sessions() as session:
            brief = get_brief(session, brief_id)
        assert brief is not None
        assert (brief.status, brief.passed) == ("complete", True)


class TestAutomaticScript:
    def test_a_passed_board_brief_gets_its_script_job_after_the_run(
        self, db: Engine, migrated_engine: sa.Engine
    ) -> None:
        written: list[str] = []

        def runner(brief_id: str, topic: str) -> None:
            with db.sessions() as session:
                complete_brief(
                    session, brief_id, brief=make_brief(), passed=True, verdicts=[],
                    rulebook_version=1, pins=PINS,
                )  # fmt: skip

        with client_for(migrated_engine, runner, script_writer=written.append) as client:
            brief_id = client.post("/briefs", json={"topic": "why cats"}).json()["id"]
            assert wait_until(lambda: written == [brief_id])
            card = client.get(f"/briefs/{brief_id}").json()["card"]
        assert card["state"] == "writing_script"

    def test_a_brief_that_did_not_pass_gets_no_script_job(
        self, db: Engine, migrated_engine: sa.Engine
    ) -> None:
        written: list[str] = []
        ran = threading.Event()

        def runner(brief_id: str, topic: str) -> None:
            with db.sessions() as session:
                complete_brief(
                    session, brief_id, brief=make_brief(), passed=False, verdicts=[],
                    rulebook_version=1, pins=PINS,
                )  # fmt: skip
            ran.set()

        with client_for(migrated_engine, runner, script_writer=written.append) as client:
            client.post("/briefs", json={"topic": "why cats"})
            assert ran.wait(timeout=5)
        assert written == []

    def test_a_run_that_crashes_after_saving_still_gets_its_script_job(
        self, db: Engine, migrated_engine: sa.Engine
    ) -> None:
        written: list[str] = []

        def runner(brief_id: str, topic: str) -> None:
            with db.sessions() as session:
                complete_brief(
                    session, brief_id, brief=make_brief(), passed=True, verdicts=[],
                    rulebook_version=1, pins=PINS,
                )  # fmt: skip
            raise RuntimeError("crashed while reporting scores")

        with client_for(migrated_engine, runner, script_writer=written.append) as client:
            brief_id = client.post("/briefs", json={"topic": "why cats"}).json()["id"]
            assert wait_until(lambda: written == [brief_id])

    def test_a_failed_check_for_a_waiting_script_fails_the_script_so_retry_shows(
        self, db: Engine, migrated_engine: sa.Engine, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        written: list[str] = []
        saved: list[str] = []

        def runner(brief_id: str, topic: str) -> None:
            with db.sessions() as session:
                complete_brief(
                    session, brief_id, brief=make_brief(), passed=True, verdicts=[],
                    rulebook_version=1, pins=PINS,
                )  # fmt: skip
            saved.append(brief_id)

        def database_hiccup(session: object, brief_id: str) -> bool:
            raise sa.exc.OperationalError("SELECT", {}, Exception("connection dropped"))

        monkeypatch.setattr(core.api.app, "has_writing_script", database_hiccup)
        with client_for(migrated_engine, runner, script_writer=written.append) as client:
            brief_id = client.post("/briefs", json={"topic": "why cats"}).json()["id"]
            assert wait_until(lambda: saved == [brief_id])
            assert wait_until(
                lambda: client.get(f"/briefs/{brief_id}").json()["card"]["state"] == "script_failed"
            )
            card = client.get(f"/briefs/{brief_id}").json()["card"]
        assert written == []
        assert card["reason"] == SCRIPT_INTERRUPTED_REASON
        with db.sessions() as session:
            brief = get_brief(session, brief_id)
        assert brief is not None
        assert (brief.status, brief.passed) == ("complete", True)

    def test_a_script_job_that_crashes_fails_only_its_script(
        self, db: Engine, migrated_engine: sa.Engine
    ) -> None:
        brief_id = db.finished_brief(with_script_row=False)

        def script_writer(requested: str) -> None:
            raise RuntimeError("boom")

        with client_for(migrated_engine, script_writer=script_writer) as client:
            client.post(f"/briefs/{brief_id}/script")
            assert wait_until(
                lambda: client.get(f"/briefs/{brief_id}").json()["card"]["state"] == "script_failed"
            )
            card = client.get(f"/briefs/{brief_id}").json()["card"]
        assert card["reason"] == "Something went wrong"


class TestShutdownAndStartup:
    def test_shutdown_fails_queued_scripts_and_never_touches_their_briefs(
        self, db: Engine, migrated_engine: sa.Engine
    ) -> None:
        first = db.finished_brief(with_script_row=False)
        second = db.finished_brief(with_script_row=False)
        release = threading.Event()
        started = threading.Event()
        written: list[str] = []

        def script_writer(brief_id: str) -> None:
            written.append(brief_id)
            started.set()
            release.wait(timeout=10)
            db.finish_script(brief_id)

        timer = threading.Timer(0.5, release.set)
        try:
            with client_for(migrated_engine, max_runs=1, script_writer=script_writer) as client:
                assert client.post(f"/briefs/{first}/script").status_code == 202
                assert started.wait(timeout=5)
                assert client.post(f"/briefs/{second}/script").status_code == 202
                timer.start()  # the running one finishes only after shutdown has begun
        finally:
            release.set()
            timer.cancel()
        assert written == [first]
        first_script, second_script = db.script(first), db.script(second)
        assert first_script is not None and first_script.status == "ready"
        assert second_script is not None
        assert (second_script.status, second_script.failure_reason) == (
            "failed", SCRIPT_INTERRUPTED_REASON,
        )  # fmt: skip
        with db.sessions() as session:
            brief = get_brief(session, second)
        assert brief is not None
        assert (brief.status, brief.passed, brief.error_detail) == ("complete", True, None)

    def test_a_run_that_passes_during_shutdown_fails_only_its_script(
        self, db: Engine, migrated_engine: sa.Engine
    ) -> None:
        started = threading.Event()
        release = threading.Event()
        written: list[str] = []

        def runner(brief_id: str, topic: str) -> None:
            started.set()
            release.wait(timeout=10)  # saves only after shutdown has begun
            with db.sessions() as session:
                complete_brief(
                    session, brief_id, brief=make_brief(), passed=True, verdicts=[],
                    rulebook_version=1, pins=PINS,
                )  # fmt: skip

        timer = threading.Timer(0.5, release.set)
        try:
            with client_for(migrated_engine, runner, script_writer=written.append) as client:
                brief_id = client.post("/briefs", json={"topic": "why cats"}).json()["id"]
                assert started.wait(timeout=5)
                timer.start()
        finally:
            release.set()
            timer.cancel()
        assert written == []
        script = db.script(brief_id)
        assert script is not None
        assert (script.status, script.failure_reason) == ("failed", SCRIPT_INTERRUPTED_REASON)
        with db.sessions() as session:
            brief = get_brief(session, brief_id)
        assert brief is not None
        assert (brief.status, brief.passed, brief.error_detail) == ("complete", True, None)

    def test_startup_marks_scripts_left_writing_as_interrupted(
        self, db: Engine, migrated_engine: sa.Engine
    ) -> None:
        brief_id = db.finished_brief()  # writing, from an earlier server

        with client_for(migrated_engine) as client:
            card = client.get(f"/briefs/{brief_id}").json()["card"]

        assert (card["state"], card["reason"]) == ("script_failed", "Interrupted")

    def test_the_startup_hook_runs_and_its_failure_never_stops_the_server(
        self, db: Engine, migrated_engine: sa.Engine
    ) -> None:
        called = threading.Event()

        def broken_startup_check() -> None:
            called.set()
            raise RuntimeError("langfuse down")

        with client_for(migrated_engine, on_startup=broken_startup_check) as client:
            assert called.wait(timeout=5)
            assert client.get("/briefs").status_code == 200


class TestBoardReads:
    def test_active_lists_running_research_and_scripts_being_written(
        self, db: Engine, client: TestClient
    ) -> None:
        running = db.running_brief()
        writing = db.finished_brief()
        ready = db.finished_brief()
        db.finish_script(ready)
        db.finished_brief(passed=False)

        items = client.get("/briefs", params={"active": "true"}).json()["items"]

        assert [item["id"] for item in items] == [writing, running]
        assert [item["card"]["state"] for item in items] == ["writing_script", "running"]

    def test_the_whole_list_is_unchanged_without_active(
        self, db: Engine, client: TestClient
    ) -> None:
        db.running_brief()
        db.finished_brief(passed=False)
        assert len(client.get("/briefs").json()["items"]) == 2

    def test_one_brief_carries_its_script_frame_by_frame(
        self, db: Engine, client: TestClient
    ) -> None:
        brief_id = db.finished_brief()
        db.finish_script(brief_id)

        body = client.get(f"/briefs/{brief_id}").json()

        frames = make_script().frames
        assert body["script"] == {
            "status": "ready",
            "prompt_name": "scriptwriter/why_story",
            "prompt_version": 5,
            "failure_reason": None,
            "frames": [
                {"title": f.title, "voiceover": f.voiceover, "scene": f.scene} for f in frames
            ],
        }
        assert body["brief"] is not None

    def test_a_failed_script_has_its_reason_and_no_frames(
        self, db: Engine, client: TestClient
    ) -> None:
        brief_id = db.finished_brief()
        db.fail_script(brief_id, "The scriptwriter prompt couldn't be read")

        script = client.get(f"/briefs/{brief_id}").json()["script"]

        assert script["status"] == "failed"
        assert script["frames"] == []
        assert script["failure_reason"] == "The scriptwriter prompt couldn't be read"

    def test_a_brief_with_no_script_has_none(self, db: Engine, client: TestClient) -> None:
        brief_id = db.finished_brief(passed=False)
        assert client.get(f"/briefs/{brief_id}").json()["script"] is None

    def test_an_errored_brief_is_unaffected(self, db: Engine, client: TestClient) -> None:
        with db.sessions() as session:
            brief_id = create_running_brief(session, topic="t", origin="api", forced=False)
            finish_brief(
                session, brief_id, status="error", passed=None, brief=None,
                error_detail="exa: http 500", rulebook_version=None, pins=PINS,
            )  # fmt: skip
        card = client.get(f"/briefs/{brief_id}").json()["card"]
        assert card["state"] == "couldnt_finish"


class TestVideosAtStartup:
    def test_startup_marks_videos_left_waiting_or_making_as_interrupted(
        self, db: Engine, migrated_engine: sa.Engine
    ) -> None:
        brief_id = db.finished_brief()
        db.finish_script(brief_id)
        with db.sessions() as session:
            script = get_script_to_film(session, brief_id)
            assert script is not None
            start_video_on_request(session, brief_id, working_dir="/w", cost_limit_usd=3.0)
            claim_waiting_video(session, brief_id)
            record_video_step(session, brief_id, "rendering")  # from an earlier server

        with client_for(migrated_engine):
            pass

        with db.sessions() as session:
            video = get_video_for_brief(session, brief_id)
        assert video is not None
        assert (video.status, video.failed_step, video.failure_reason) == (
            "failed",
            "rendering",
            VIDEO_INTERRUPTED_REASON,
        )
