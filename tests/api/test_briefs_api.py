"""Tests for the briefs API against the real test database, with an injected pipeline runner."""

import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Literal

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from pydantic import JsonValue
from sqlmodel import Session

from agents.research.pipeline.check_main_answer import MAIN_ANSWER_FAILED
from agents.research.pipeline.run import PipelineRunner, run_stub_pipeline
from agents.research.pipeline.schemas import GatedBrief
from core.api.app import BoardScriptWriter, create_app
from core.api.models import brief_doc
from core.api.video_lane import VideoJob
from core.config import Settings, load_settings
from core.db.briefs_repo import (
    Judged,
    Outcome,
    Pins,
    SourcePage,
    VerdictRow,
    complete_brief,
    create_running_brief,
    finish_brief,
    get_brief,
    insert_verdicts,
    save_source_pages,
    set_angle,
    set_current_step,
    set_second_angle,
)
from core.db.connection import session_factory
from tests.db.test_briefs_repo import make_brief

TOPIC_ERROR = {"error": "topic must be 1\u2013200 characters"}
DETAIL_FIELDS = {
    "id",
    "topic",
    "topic_type",
    "status",
    "passed",
    "error_detail",
    "schema_version",
    "rulebook_version",
    "created_at",
    "updated_at",
    "finished_at",
    "facts_judged",
    "judged_with",
    "angle_question",
    "angle_source",
    "angle_attempt",
    "first_angle_question",
    "first_angle_failure",
    "card",
    "brief",
    "verdicts",
    "removed_facts",
    "unsure_facts",
    "fact_check_counts",
    "script",
    "video",
}
SUMMARY_FIELDS = DETAIL_FIELDS - {
    "brief", "verdicts", "removed_facts", "unsure_facts", "fact_check_counts", "script", "video"
}  # fmt: skip
PINS = Pins(steps={}, embedding_model=None)


def make_settings(max_runs: int = 2) -> Settings:
    return load_settings(
        {
            "OPENROUTER_API_KEY": "k",
            "EXA_API_KEY": "k",
            "LANGFUSE_PUBLIC_KEY": "k",
            "LANGFUSE_SECRET_KEY": "k",
            "LANGFUSE_BASE_URL": "https://example.test",
            "DATABASE_URL": "postgresql://unused",
            "SIMONE_MAX_CONCURRENT_RUNS": str(max_runs),
        }
    )


def wait_until(condition: Callable[[], bool], timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return condition()


def noop_runner(brief_id: str, topic: str) -> None:
    del brief_id, topic


def noop_script_writer(brief_id: str) -> None:
    del brief_id


@contextmanager
def client_for(
    engine: sa.Engine,
    runner: PipelineRunner = noop_runner,
    max_runs: int = 2,
    script_writer: BoardScriptWriter = noop_script_writer,
    on_startup: Callable[[], None] | None = None,
    video_job: VideoJob | None = None,
    video_tools_problem: Callable[[], str | None] = lambda: None,
    reveal_in_folder: Callable[[Path], None] = lambda path: None,
    can_show_in_folder: bool = True,
) -> Iterator[TestClient]:
    app = create_app(
        settings=make_settings(max_runs),
        session_factory=session_factory(engine),
        runner=runner,
        script_writer=script_writer,
        on_startup=on_startup,
        video_job=video_job,
        video_tools_problem=video_tools_problem,
        reveal_in_folder=reveal_in_folder,
        can_show_in_folder=can_show_in_folder,
    )
    with TestClient(app) as client:
        yield client


@pytest.fixture
def client(session: object, migrated_engine: sa.Engine) -> Iterator[TestClient]:
    """A client with a no-op runner on a clean (truncated) test database."""
    with client_for(migrated_engine) as test_client:
        yield test_client


def without_times(card: JsonValue) -> dict[str, JsonValue]:
    """The card without how long each stage took, which is different on every run."""
    assert isinstance(card, dict) and "times" in card
    return {name: value for name, value in card.items() if name != "times"}


class TestPostBriefs:
    def test_accepts_topic(self, client: TestClient) -> None:
        response = client.post("/briefs", json={"topic": "why we procrastinate"})
        assert response.status_code == 202
        body = response.json()
        assert set(body) == {"id", "status"}
        assert body["id"].startswith("b_")
        assert body["status"] == "running"

    def test_trims_topic_before_storing(self, client: TestClient) -> None:
        created = client.post("/briefs", json={"topic": "  why we procrastinate \n"}).json()
        stored = client.get(f"/briefs/{created['id']}").json()
        assert stored["topic"] == "why we procrastinate"

    def test_accepts_200_char_topic(self, client: TestClient) -> None:
        assert client.post("/briefs", json={"topic": "x" * 200}).status_code == 202

    @pytest.mark.parametrize(
        "payload",
        [
            {"topic": ""},
            {"topic": "   "},
            {"topic": "x" * 201},
            {"topic": " " + "x" * 201 + " "},
            {},
            {"topic": 123},
            {"topic": None},
            {"topic": ["a"]},
            {"topic": "ok", "force": "maybe"},
        ],
    )
    def test_invalid_topic_is_400(self, client: TestClient, payload: dict[str, object]) -> None:
        response = client.post("/briefs", json=payload)
        assert response.status_code == 400
        assert response.json() == TOPIC_ERROR

    def test_non_json_body_is_400(self, client: TestClient) -> None:
        response = client.post(
            "/briefs", content=b"not json", headers={"content-type": "application/json"}
        )
        assert response.status_code == 400
        assert response.json() == TOPIC_ERROR

    def test_invalid_requests_create_nothing(
        self, client: TestClient, migrated_engine: sa.Engine
    ) -> None:
        client.post("/briefs", json={"topic": ""})
        with migrated_engine.connect() as connection:
            count = connection.execute(sa.text("SELECT count(*) FROM briefs")).scalar_one()
        assert count == 0

    def test_force_is_accepted(self, client: TestClient) -> None:
        for force in (True, False):
            response = client.post("/briefs", json={"topic": "t", "force": force})
            assert response.status_code == 202


class TestBackgroundRun:
    def test_runner_called_once_with_id_and_trimmed_topic(self, migrated_engine: sa.Engine) -> None:
        calls: list[tuple[str, str]] = []

        def runner(brief_id: str, topic: str) -> None:
            calls.append((brief_id, topic))

        with client_for(migrated_engine, runner) as client:
            created = client.post("/briefs", json={"topic": "  hello "}).json()
            assert wait_until(lambda: len(calls) == 1)
        assert calls == [(created["id"], "hello")]

    def test_stub_pipeline_ends_in_error(self, migrated_engine: sa.Engine) -> None:
        factory = session_factory(migrated_engine)
        with client_for(migrated_engine, run_stub_pipeline(factory)) as client:
            created = client.post("/briefs", json={"topic": "why we procrastinate"}).json()
            assert wait_until(
                lambda: client.get(f"/briefs/{created['id']}").json()["status"] != "running"
            )
            body = client.get(f"/briefs/{created['id']}").json()
        assert body["status"] == "error"
        assert body["error_detail"] == "pipeline not implemented"
        assert body["passed"] is None
        assert body["brief"] is None

    def test_runner_exception_does_not_break_server(self, migrated_engine: sa.Engine) -> None:
        def runner(brief_id: str, topic: str) -> None:
            raise RuntimeError("boom")

        with client_for(migrated_engine, runner) as client:
            assert client.post("/briefs", json={"topic": "a"}).status_code == 202
            assert client.post("/briefs", json={"topic": "b"}).status_code == 202
            assert client.get("/briefs").status_code == 200

    def test_at_most_max_runs_execute_at_once(self, migrated_engine: sa.Engine) -> None:
        lock = threading.Lock()
        release = threading.Event()
        started: list[str] = []
        active = 0
        peak = 0

        def runner(brief_id: str, topic: str) -> None:
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
                started.append(brief_id)
            release.wait(timeout=10)
            with lock:
                active -= 1

        try:
            with client_for(migrated_engine, runner, max_runs=2) as client:
                for n in range(3):
                    assert client.post("/briefs", json={"topic": f"t{n}"}).status_code == 202
                assert wait_until(lambda: len(started) == 2)
                time.sleep(0.3)  # give a (wrongly) unbounded third run time to start
                assert len(started) == 2
                release.set()
                assert wait_until(lambda: len(started) == 3)
        finally:
            release.set()
        assert peak == 2

    def test_shutdown_waits_for_running_work(self, migrated_engine: sa.Engine) -> None:
        started = threading.Event()
        finished = threading.Event()

        def runner(brief_id: str, topic: str) -> None:
            started.set()
            time.sleep(0.4)
            finished.set()

        with client_for(migrated_engine, runner) as client:
            client.post("/briefs", json={"topic": "t"})
            assert started.wait(timeout=5)
        assert finished.is_set()

    def test_shutdown_cancels_queued_runs_and_marks_them_interrupted(
        self, session: object, migrated_engine: sa.Engine
    ) -> None:
        factory = session_factory(migrated_engine)
        release = threading.Event()
        started = threading.Event()
        calls: list[str] = []

        def runner(brief_id: str, topic: str) -> None:
            calls.append(brief_id)
            started.set()
            release.wait(timeout=10)
            with factory() as db:
                finish_brief(
                    db, brief_id, status="error", passed=None, brief=None,
                    error_detail="ran", rulebook_version=None, pins=PINS,
                )  # fmt: skip

        timer = threading.Timer(0.5, release.set)
        try:
            with client_for(migrated_engine, runner, max_runs=1) as client:
                ids = [
                    client.post("/briefs", json={"topic": f"t{n}"}).json()["id"] for n in range(3)
                ]
                assert started.wait(timeout=5)
                timer.start()  # the running one finishes only after shutdown has begun
        finally:
            release.set()
            timer.cancel()
        assert calls == [ids[0]]  # the queued runs never started
        details = {}
        for brief_id in ids:
            with factory() as db:
                record = get_brief(db, brief_id)
            assert record is not None
            details[brief_id] = (record.status, record.error_detail)
        assert details == {
            ids[0]: ("error", "ran"),
            ids[1]: ("error", "interrupted"),
            ids[2]: ("error", "interrupted"),
        }

    def test_submit_during_shutdown_is_503_and_marks_the_row_interrupted(
        self, session: object, migrated_engine: sa.Engine, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def refuse(*args: object, **kwargs: object) -> object:
            raise RuntimeError("cannot schedule new futures after shutdown")

        monkeypatch.setattr(ThreadPoolExecutor, "submit", refuse)
        with client_for(migrated_engine) as client:
            response = client.post("/briefs", json={"topic": "late"})
            assert response.status_code == 503
            assert response.json() == {"error": "server is shutting down"}
            [item] = client.get("/briefs").json()["items"]
        assert (item["status"], item["error_detail"]) == ("error", "interrupted")

    def test_pool_is_shut_down_on_lifespan_exit(self, migrated_engine: sa.Engine) -> None:
        app = create_app(
            settings=make_settings(),
            session_factory=session_factory(migrated_engine),
            runner=noop_runner,
            script_writer=noop_script_writer,
        )
        with TestClient(app):
            pass
        with TestClient(app, raise_server_exceptions=False) as client:
            # Lifespan runs again on re-entry, so the app must build a fresh pool each time.
            assert client.post("/briefs", json={"topic": "t"}).status_code == 202


class TestStartupCleanup:
    """A starting server runs nothing yet, so every api brief still running is dead."""

    def seed_running(self, engine: sa.Engine) -> tuple[str, str]:
        with session_factory(engine)() as db:
            api = create_running_brief(db, topic="dead", origin="api", forced=False)
            experiment = create_running_brief(db, topic="exp", origin="experiment", forced=False)
            db.execute(
                sa.text("UPDATE briefs SET current_step = 'extracting_claims' WHERE id = :id"),
                {"id": api},
            )
            db.commit()
        return api, experiment

    def test_marks_api_running_briefs_interrupted_and_leaves_experiment_runs_alone(
        self, session: object, migrated_engine: sa.Engine
    ) -> None:
        api, experiment = self.seed_running(migrated_engine)
        with client_for(migrated_engine) as client:
            body = client.get(f"/briefs/{api}").json()
            exp = client.get(f"/briefs/{experiment}").json()
        assert (body["status"], body["passed"], body["error_detail"]) == (
            "error", None, "interrupted",
        )  # fmt: skip
        assert without_times(body["card"]) == {
            "column": "issues", "state": "couldnt_finish", "step": None,
            "reason": "Interrupted", "fact_count": None,
            "angle_question": None, "angle_source": None, "angle_attempt": None,
            "first_angle_question": None, "first_angle_failure": None, "video_cost_usd": None,
            "is_writing_post": False,
            "is_posting": False,
            "youtube_address": None,
            "posting_failure_reason": None,
            "in_issues": True,
            "note": None,
            "note_addressed": False,
        }  # fmt: skip
        assert exp["status"] == "running"
        with session_factory(migrated_engine)() as db:
            row = db.execute(
                sa.text("SELECT heartbeat_at, current_step FROM briefs WHERE id = :id"),
                {"id": api},
            ).one()
            kinds = db.execute(
                sa.text("SELECT kind, detail FROM brief_events WHERE brief_id = :id ORDER BY id"),
                {"id": api},
            ).all()
        assert tuple(row) == (None, None)
        assert [tuple(k) for k in kinds] == [
            ("created", None),
            ("status_changed", {"from": "running", "to": "error"}),
        ]

    def test_runs_before_the_server_accepts_work(
        self, session: object, migrated_engine: sa.Engine
    ) -> None:
        api, _ = self.seed_running(migrated_engine)
        with client_for(migrated_engine) as client:
            new = client.post("/briefs", json={"topic": "fresh"}).json()["id"]
            statuses = {i["id"]: i["status"] for i in client.get("/briefs").json()["items"]}
        assert statuses == {api: "error", new: "running"}

    def test_a_database_that_cannot_be_reached_does_not_stop_the_server_starting(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        def broken_factory() -> Session:
            raise RuntimeError("down")

        app = create_app(
            settings=make_settings(),
            session_factory=broken_factory,
            runner=noop_runner,
            script_writer=noop_script_writer,
        )
        with TestClient(app, raise_server_exceptions=False):
            pass
        assert "could not mark interrupted runs at startup" in caplog.text


def test_unexpected_exception_is_a_generic_500_json(migrated_engine: sa.Engine) -> None:
    def broken_factory() -> Session:
        raise RuntimeError("secret connection string")

    app = create_app(
        settings=make_settings(),
        session_factory=broken_factory,
        runner=noop_runner,
        script_writer=noop_script_writer,
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/briefs")
    assert response.status_code == 500
    assert response.json() == {"error": "internal error"}
    assert "secret" not in response.text


def seed_complete_brief(engine: sa.Engine) -> str:
    factory = session_factory(engine)
    with factory() as db:
        brief_id = create_running_brief(db, topic="seeded", origin="api", forced=False)
        brief = make_brief()
        assert finish_brief(
            db,
            brief_id,
            status="complete",
            passed=True,
            brief=brief,
            error_detail=None,
            rulebook_version=1,
            pins=PINS,
        )
        insert_verdicts(
            db,
            brief_id,
            [
                VerdictRow(
                    criterion="M1",
                    source="code",
                    claim_id="C1",
                    verdict="pass",
                    reason=None,
                    rulebook_version=1,
                )
            ],
        )
    return brief_id


def seed_validated_brief(engine: sa.Engine) -> str:
    factory = session_factory(engine)
    with factory() as db:
        brief_id = create_running_brief(db, topic="validated", origin="api", forced=False)
        verdicts = [
            VerdictRow(
                criterion="M1", source="code", claim_id=None, verdict="fail",
                reason="K3 cites C99, which does not exist", rulebook_version=1,
            ),
            VerdictRow(
                criterion="M2", source="code", claim_id="C1", verdict="pass",
                reason=None, rulebook_version=1,
            ),
        ]  # fmt: skip
        assert complete_brief(
            db, brief_id, brief=make_brief(), passed=False, verdicts=verdicts,
            rulebook_version=1, pins=PINS,
        )  # fmt: skip
    return brief_id


class TestGetBrief:
    def test_returns_verdicts_of_a_completed_brief(
        self, client: TestClient, migrated_engine: sa.Engine
    ) -> None:
        brief_id = seed_validated_brief(migrated_engine)
        body = client.get(f"/briefs/{brief_id}").json()
        assert (body["status"], body["passed"], body["rulebook_version"]) == ("complete", False, 1)
        assert body["brief"]["topic"] == "why we procrastinate"
        c1_text = next(c["text"] for c in body["brief"]["claims"] if c["id"] == "C1")
        assert body["verdicts"] == [
            {
                "criterion": "M1", "check_name": "Format check", "source": "code",
                "claim_id": None, "fact": None, "verdict": "fail",
                "reason": "K3 cites C99, which does not exist",
            },
            {
                "criterion": "M2", "check_name": "Quote check", "source": "code",
                "claim_id": "C1", "fact": c1_text, "verdict": "pass", "reason": None,
            },
        ]  # fmt: skip

    def test_fact_is_none_when_claim_id_is_not_in_the_brief(
        self, client: TestClient, migrated_engine: sa.Engine
    ) -> None:
        factory = session_factory(migrated_engine)
        with factory() as db:
            brief_id = create_running_brief(db, topic="dangling", origin="api", forced=False)
            assert complete_brief(
                db, brief_id, brief=make_brief(), passed=False, rulebook_version=1, pins=PINS,
                verdicts=[
                    VerdictRow(
                        criterion="M2", source="code", claim_id="C99", verdict="fail",
                        reason="not_found", rulebook_version=1,
                    )
                ],
            )  # fmt: skip
        verdict = client.get(f"/briefs/{brief_id}").json()["verdicts"][0]
        assert (verdict["claim_id"], verdict["fact"]) == ("C99", None)

    def test_returns_contract_fields(self, client: TestClient, migrated_engine: sa.Engine) -> None:
        brief_id = seed_complete_brief(migrated_engine)
        response = client.get(f"/briefs/{brief_id}")
        assert response.status_code == 200
        body = response.json()
        assert set(body) == DETAIL_FIELDS
        assert body["id"] == brief_id
        assert body["status"] == "complete"
        assert body["passed"] is True
        assert body["schema_version"] == 1
        assert body["rulebook_version"] == 1
        assert body["brief"]["topic"] == "why we procrastinate"
        c1_text = next(c["text"] for c in body["brief"]["claims"] if c["id"] == "C1")
        assert body["verdicts"] == [
            {
                "criterion": "M1",
                "check_name": "Format check",
                "source": "code",
                "claim_id": "C1",
                "fact": c1_text,
                "verdict": "pass",
                "reason": None,
            }
        ]
        assert body["created_at"] and body["updated_at"]
        assert body["finished_at"] is not None


class TestFinishedAt:
    def test_a_finished_brief_shows_when_it_ended_in_list_and_detail(
        self, client: TestClient, migrated_engine: sa.Engine
    ) -> None:
        brief_id = seed_complete_brief(migrated_engine)
        with migrated_engine.connect() as connection:
            stored = connection.execute(
                sa.text("SELECT finished_at FROM briefs WHERE id = :id"), {"id": brief_id}
            ).scalar_one()
        assert isinstance(stored, datetime)
        detail = client.get(f"/briefs/{brief_id}").json()["finished_at"]
        [item] = client.get("/briefs").json()["items"]
        assert datetime.fromisoformat(detail) == stored
        assert item["finished_at"] == detail

    def test_a_running_brief_has_none(self, client: TestClient) -> None:
        brief_id = client.post("/briefs", json={"topic": "t"}).json()["id"]
        assert client.get(f"/briefs/{brief_id}").json()["finished_at"] is None
        [item] = client.get("/briefs").json()["items"]
        assert item["finished_at"] is None

    def test_a_gated_brief_reads_back_with_judge_rows_named_and_their_snapshot_facts(
        self, client: TestClient, migrated_engine: sa.Engine
    ) -> None:
        document = make_brief().model_dump(mode="json")
        document.update(summary=None, angle=None, key_points=[])
        gated = GatedBrief.model_validate(document)
        removed = {"text": "a removed fact", "quotes": [], "source_ids": ["S1"]}
        judge = VerdictRow(
            criterion="M3", source="judge", claim_id="C9", verdict=None,
            reason="could not be checked: the judge refused it", rulebook_version=2,
            judge_model="anthropic/claude-sonnet-5.5", judge_provider="anthropic",
            prompt_version="simone/judge-true@1", judge_sources=[], outcome="removed",
            fact=removed,
        )  # fmt: skip
        factory = session_factory(migrated_engine)
        with factory() as db:
            brief_id = create_running_brief(db, topic="gated", origin="api", forced=False)
            assert complete_brief(
                db, brief_id, brief=gated, passed=True, verdicts=[], rulebook_version=2,
                pins=PINS, judged=Judged([judge], {"judged": 1}, {"M3": {"model": "m"}}),
            )  # fmt: skip
        body = client.get(f"/briefs/{brief_id}").json()
        assert body["schema_version"] == 2
        assert (body["brief"]["summary"], body["brief"]["angle"]) == (None, None)
        assert body["brief"]["key_points"] == []
        assert body["verdicts"] == [
            {
                "criterion": "M3", "check_name": "Accuracy check", "source": "judge",
                "claim_id": "C9", "fact": "a removed fact", "verdict": None,
                "reason": "could not be checked: the judge refused it",
            }
        ]  # fmt: skip

    def test_running_brief(self, client: TestClient) -> None:
        created = client.post("/briefs", json={"topic": "t"}).json()
        body = client.get(f"/briefs/{created['id']}").json()
        assert set(body) == DETAIL_FIELDS
        assert body["status"] == "running"
        assert body["brief"] is None
        assert body["verdicts"] == []

    def test_unknown_id_is_404(self, client: TestClient) -> None:
        response = client.get("/briefs/b_does_not_exist")
        assert response.status_code == 404
        assert response.json() == {"error": "not found"}


JUDGED_WITH: dict[str, JsonValue] = {
    "M2": {"model": "typesafe/jev-1.14", "wording": "w1"},
    "M3": {
        "model": "anthropic/claude-sonnet-5.5",
        "provider": "anthropic",
        "reasoning_effort": "low",
        "prompt_version": "simone/judge-true@1",
    },
}
JUDGED_WITH_OUT = {
    "M2": "typesafe/jev-1.14",
    "M3": "anthropic/claude-sonnet-5.5 \u00b7 simone/judge-true v1",
}


def judge_row(
    criterion: Literal["M2", "M3"],
    claim_id: str,
    verdict: Literal["pass", "fail", "unsure"] | None,
    outcome: Outcome | None,
    *,
    reason: str = "ok",
    sources: JsonValue = None,
) -> VerdictRow:
    m3 = criterion == "M3"
    if sources is None:
        sources = (
            [{"url": f"https://ev.com/{claim_id}", "title": "Ev", "line": "a line"}]
            if m3
            else [{"source_id": "S1", "status": "backs", "noul": 0.9}]
        )
    return VerdictRow(
        criterion=criterion, source="judge", claim_id=claim_id, verdict=verdict,
        reason=reason, rulebook_version=2,
        judge_model="anthropic/claude-sonnet-5.5" if m3 else "typesafe/jev-1.14",
        judge_provider="anthropic" if m3 else None,
        prompt_version="simone/judge-true@1" if m3 else None,
        judge_sources=sources, outcome=outcome,
        fact={
            "text": f"judged {claim_id}",
            "quotes": [{"source_id": "S1", "text": f"quote of {claim_id}"}],
            "source_ids": ["S1"],
        },
    )  # fmt: skip


def gate_rows() -> list[VerdictRow]:
    """C1-C7 kept, C8 unsure on M3, C9 removed by M3, C10 removed: no quote could be looked up."""
    rows: list[VerdictRow] = []
    for n in range(1, 8):
        rows += [judge_row("M2", f"C{n}", "pass", "kept"), judge_row("M3", f"C{n}", "pass", "kept")]
    rows += [
        judge_row("M2", "C8", "pass", "unsure"),
        judge_row("M3", "C8", "unsure", "unsure", reason="Only one source mentions it."),
        judge_row("M2", "C9", "pass", "removed"),
        judge_row("M3", "C9", "fail", "removed", reason="Sources say it may help sleep."),
        judge_row(
            "M2", "C10", "unsure", "removed", reason="S2: page text unavailable",
            sources=[{"source_id": "S2", "status": "no_page", "noul": None}],
        ),
        judge_row("M3", "C10", "pass", "removed"),
    ]  # fmt: skip
    return rows


REMOVED_FACTS = [
    {
        "id": "C9",
        "fact": "judged C9",
        "quotes": [{"source_id": "S1", "text": "quote of C9"}],
        "removed_by": "Accuracy check",
        "reason": "Sources say it may help sleep.",
        "sources": ["https://ev.com/C9"],
    },
    {
        "id": "C10",
        "fact": "judged C10",
        "quotes": [{"source_id": "S1", "text": "quote of C10"}],
        "removed_by": "Quote supports fact",
        "reason": "S2: page text unavailable",
        "sources": ["https://e.com/a"],
    },
]


def seed_gated(engine: sa.Engine, *, insufficient: bool = False) -> str:
    judged = Judged(gate_rows(), {"judged": 10, "removed": ["C9", "C10"]}, JUDGED_WITH)
    factory = session_factory(engine)
    with factory() as db:
        brief_id = create_running_brief(db, topic="gated", origin="api", forced=False)
        save_source_pages(db, brief_id, [SourcePage("S1", "https://e.com/a", "page text")])
        if insufficient:
            assert finish_brief(
                db, brief_id, status="insufficient", passed=None, brief=None,
                error_detail="not enough verified facts", rulebook_version=None, pins=PINS,
                judged=judged,
            )  # fmt: skip
        else:
            gated = GatedBrief.model_validate(make_brief().model_dump(mode="json"))
            assert complete_brief(
                db, brief_id, brief=gated, passed=True, verdicts=[], rulebook_version=2,
                pins=PINS, judged=judged,
            )  # fmt: skip
    return brief_id


class TestJudgedBriefs:
    def test_a_passed_gated_brief_shows_its_checks_and_what_was_removed(
        self, client: TestClient, migrated_engine: sa.Engine
    ) -> None:
        body = client.get(f"/briefs/{seed_gated(migrated_engine)}").json()
        assert set(body) == DETAIL_FIELDS
        assert (body["facts_judged"], body["judged_with"]) == (True, JUDGED_WITH_OUT)
        checked = {c["id"]: (c["checked"], c["unsure_reason"]) for c in body["brief"]["claims"]}
        assert checked == {
            **{f"C{n}": ("pass", None) for n in range(1, 8)},
            "C8": ("unsure", "Only one source mentions it."),
        }
        assert body["removed_facts"] == REMOVED_FACTS
        m3_c9 = next(v for v in body["verdicts"] if (v["claim_id"], v["criterion"]) == ("C9", "M3"))
        assert (m3_c9["check_name"], m3_c9["fact"]) == ("Accuracy check", "judged C9")

    def test_an_insufficient_brief_still_lists_its_removed_facts(
        self, client: TestClient, migrated_engine: sa.Engine
    ) -> None:
        body = client.get(f"/briefs/{seed_gated(migrated_engine, insufficient=True)}").json()
        assert (body["status"], body["brief"]) == ("insufficient", None)
        assert (body["facts_judged"], body["judged_with"]) == (True, JUDGED_WITH_OUT)
        assert body["removed_facts"] == REMOVED_FACTS

    def test_an_insufficient_brief_lists_the_facts_the_judges_were_unsure_about(
        self, client: TestClient, migrated_engine: sa.Engine
    ) -> None:
        body = client.get(f"/briefs/{seed_gated(migrated_engine, insufficient=True)}").json()
        assert body["unsure_facts"] == [
            {"id": "C8", "fact": "judged C8", "reason": "Only one source mentions it."}
        ]

    def test_a_judged_brief_counts_its_checked_facts(
        self, client: TestClient, migrated_engine: sa.Engine
    ) -> None:
        body = client.get(f"/briefs/{seed_gated(migrated_engine, insufficient=True)}").json()
        assert body["fact_check_counts"] == {
            "checked": 10, "passed": 7, "unsure": 1, "removed": 2, "needed": 8,
        }  # fmt: skip

    def test_the_main_answers_own_rows_never_count_as_a_fact(
        self, client: TestClient, migrated_engine: sa.Engine
    ) -> None:
        """Whatever the rows say, only facts are counted, listed as removed or listed as unsure."""
        answer_verdicts: list[tuple[Literal["pass", "fail", "unsure"], Outcome]] = [
            ("pass", "kept"), ("fail", "removed"), ("unsure", "unsure"),
        ]  # fmt: skip
        for verdict, outcome in answer_verdicts:
            rows = [
                judge_row("M2", "C1", "pass", "kept"),
                judge_row("M3", "C1", "pass", "kept"),
                judge_row("M3", "answer", verdict, outcome),
                judge_row("M2", "answer", verdict, None),
            ]
            with session_factory(migrated_engine)() as db:
                brief_id = create_running_brief(db, topic="answer", origin="api", forced=False)
                assert finish_brief(
                    db, brief_id, status="insufficient", passed=None, brief=None,
                    error_detail="not enough verified facts", rulebook_version=None, pins=PINS,
                    judged=Judged(rows, {"judged": 1}, JUDGED_WITH),
                )  # fmt: skip
            body = client.get(f"/briefs/{brief_id}").json()
            assert body["fact_check_counts"] == {
                "checked": 1, "passed": 1, "unsure": 0, "removed": 0, "needed": 8,
            }  # fmt: skip
            assert (body["removed_facts"], body["unsure_facts"]) == ([], [])

    def test_a_failed_main_answer_lists_its_failed_facts_but_no_count_against_the_minimum(
        self, client: TestClient, migrated_engine: sa.Engine
    ) -> None:
        """Only the answer's 1 to 3 facts were judged, so "8 must pass" was never the test."""
        rows = [
            judge_row("M2", "C9", "pass", "removed"),
            judge_row("M3", "C9", "fail", "removed", reason="It is a myth."),
            judge_row("M3", "answer", "pass", None),
        ]
        with session_factory(migrated_engine)() as db:
            brief_id = create_running_brief(db, topic="answer", origin="api", forced=False)
            assert finish_brief(
                db, brief_id, status="insufficient", passed=None, brief=None,
                error_detail=MAIN_ANSWER_FAILED, rulebook_version=None, pins=PINS,
                judged=Judged(rows, {"judged": 1}, JUDGED_WITH),
            )  # fmt: skip
        body = client.get(f"/briefs/{brief_id}").json()
        assert body["fact_check_counts"] is None
        assert [fact["id"] for fact in body["removed_facts"]] == ["C9"]

    def test_a_fact_failed_by_both_judges_names_both_checks(
        self, client: TestClient, migrated_engine: sa.Engine
    ) -> None:
        rows = [
            judge_row("M2", "C9", "fail", "removed", reason="S1: doesn't back (0.10)"),
            judge_row(
                "M3", "C9", None, "removed", reason="could not be checked: refused", sources=[]
            ),
        ]
        factory = session_factory(migrated_engine)
        with factory() as db:
            brief_id = create_running_brief(db, topic="both", origin="api", forced=False)
            save_source_pages(db, brief_id, [SourcePage("S1", "https://e.com/a", "page text")])
            assert finish_brief(
                db, brief_id, status="insufficient", passed=None, brief=None,
                error_detail="not enough verified facts", rulebook_version=None, pins=PINS,
                judged=Judged(rows, {"judged": 1}, JUDGED_WITH),
            )  # fmt: skip
        [removed] = client.get(f"/briefs/{brief_id}").json()["removed_facts"]
        assert removed["removed_by"] == "Quote supports fact, Accuracy check"
        assert removed["reason"] == "S1: doesn't back (0.10)\ncould not be checked: refused"
        assert removed["sources"] == ["https://e.com/a"]

    def test_an_experiment_brief_is_not_judged(
        self, client: TestClient, migrated_engine: sa.Engine
    ) -> None:
        factory = session_factory(migrated_engine)
        with factory() as db:
            brief_id = create_running_brief(db, topic="exp", origin="experiment", forced=False)
            assert complete_brief(
                db, brief_id, brief=make_brief(), passed=True, verdicts=[], rulebook_version=2,
                pins=PINS,
            )  # fmt: skip
        body = client.get(f"/briefs/{brief_id}").json()
        assert (body["facts_judged"], body["judged_with"], body["removed_facts"]) == (
            False, None, [],
        )  # fmt: skip
        assert body["fact_check_counts"] is None
        assert {(c["checked"], c["unsure_reason"]) for c in body["brief"]["claims"]} == {
            ("not judged", None)
        }

    def test_an_old_v1_brief_with_code_m2_rows_is_not_judged(
        self, client: TestClient, migrated_engine: sa.Engine
    ) -> None:
        body = client.get(f"/briefs/{seed_validated_brief(migrated_engine)}").json()
        assert (body["schema_version"], body["facts_judged"], body["removed_facts"]) == (
            1, False, [],
        )  # fmt: skip
        assert {c["checked"] for c in body["brief"]["claims"]} == {"not judged"}
        assert "unsure_reason" in body["brief"]["claims"][0]

    def test_list_items_say_whether_facts_were_judged(
        self, client: TestClient, migrated_engine: sa.Engine
    ) -> None:
        gated = seed_gated(migrated_engine)
        plain = seed_complete_brief(migrated_engine)
        items = {i["id"]: i for i in client.get("/briefs").json()["items"]}
        assert (items[gated]["facts_judged"], items[gated]["judged_with"]) == (
            True, JUDGED_WITH_OUT,
        )  # fmt: skip
        assert (items[plain]["facts_judged"], items[plain]["judged_with"]) == (False, None)


class TestListBriefs:
    def test_empty(self, client: TestClient) -> None:
        response = client.get("/briefs")
        assert response.status_code == 200
        assert response.json() == {"items": [], "next_cursor": None}

    def test_summary_fields_and_newest_first(self, client: TestClient) -> None:
        ids = [client.post("/briefs", json={"topic": f"t{n}"}).json()["id"] for n in range(3)]
        body = client.get("/briefs").json()
        assert [item["id"] for item in body["items"]] == list(reversed(ids))
        assert all(set(item) == SUMMARY_FIELDS for item in body["items"])
        assert body["next_cursor"] is None

    def test_pagination(self, client: TestClient) -> None:
        ids = [client.post("/briefs", json={"topic": f"t{n}"}).json()["id"] for n in range(3)]
        first = client.get("/briefs", params={"limit": 2}).json()
        assert [i["id"] for i in first["items"]] == [ids[2], ids[1]]
        assert first["next_cursor"] is not None
        second = client.get("/briefs", params={"limit": 2, "cursor": first["next_cursor"]}).json()
        assert [i["id"] for i in second["items"]] == [ids[0]]
        assert second["next_cursor"] is None

    def test_filters_status_and_passed(
        self, client: TestClient, migrated_engine: sa.Engine
    ) -> None:
        done = seed_complete_brief(migrated_engine)
        running = client.post("/briefs", json={"topic": "t"}).json()["id"]
        by_status = client.get("/briefs", params={"status": "complete"}).json()["items"]
        assert [i["id"] for i in by_status] == [done]
        by_running = client.get("/briefs", params={"status": "running"}).json()["items"]
        assert [i["id"] for i in by_running] == [running]
        by_passed = client.get("/briefs", params={"passed": "true"}).json()["items"]
        assert [i["id"] for i in by_passed] == [done]
        assert client.get("/briefs", params={"passed": "false"}).json()["items"] == []

    def test_origin_defaults_to_api(self, client: TestClient, migrated_engine: sa.Engine) -> None:
        with session_factory(migrated_engine)() as db:
            experiment = create_running_brief(db, topic="x", origin="experiment", forced=False)
        api_id = client.post("/briefs", json={"topic": "t"}).json()["id"]
        default = client.get("/briefs").json()["items"]
        assert [i["id"] for i in default] == [api_id]
        exp = client.get("/briefs", params={"origin": "experiment"}).json()["items"]
        assert [i["id"] for i in exp] == [experiment]

    def test_limit_default_50_max_100(self, client: TestClient) -> None:
        assert client.get("/briefs", params={"limit": 100}).status_code == 200
        for bad in ("101", "0", "-1", "abc"):
            response = client.get("/briefs", params={"limit": bad})
            assert response.status_code == 400
            assert set(response.json()) == {"error"}
            assert "limit" in response.json()["error"]

    def test_invalid_filters_are_400_with_error_shape(self, client: TestClient) -> None:
        for params in ({"status": "bogus"}, {"origin": "bogus"}, {"passed": "maybe"}):
            response = client.get("/briefs", params=params)
            assert response.status_code == 400
            assert set(response.json()) == {"error"}


class TestCards:
    def list_card(self, client: TestClient, brief_id: str) -> JsonValue:
        items: list[dict[str, JsonValue]] = client.get("/briefs").json()["items"]
        return next(item["card"] for item in items if item["id"] == brief_id)

    def test_a_running_brief_shows_its_step_in_list_and_detail(
        self, client: TestClient, migrated_engine: sa.Engine
    ) -> None:
        brief_id = client.post("/briefs", json={"topic": "t"}).json()["id"]
        with session_factory(migrated_engine)() as db:
            assert set_current_step(db, brief_id, "extracting_claims")
        expected = {
            "column": "researching", "state": "running",
            "step": {"number": 3, "total": 10, "label": "Extracting claims"},
            "reason": None, "fact_count": None,
            "angle_question": None, "angle_source": None, "angle_attempt": None,
            "first_angle_question": None, "first_angle_failure": None, "video_cost_usd": None,
            "is_writing_post": False,
            "is_posting": False,
            "youtube_address": None,
            "posting_failure_reason": None,
            "in_issues": False,
            "note": None,
            "note_addressed": False,
        }  # fmt: skip
        assert without_times(client.get(f"/briefs/{brief_id}").json()["card"]) == expected
        assert without_times(self.list_card(client, brief_id)) == expected

    def test_a_ready_brief_counts_its_facts_the_same_in_list_and_detail(
        self, client: TestClient, migrated_engine: sa.Engine
    ) -> None:
        brief_id = seed_gated(migrated_engine)  # saved passed, so its script is being written
        expected = {
            "column": "brief_ready", "state": "writing_script", "step": None, "reason": None,
            "fact_count": 8, "angle_question": None, "angle_source": None, "angle_attempt": None,
            "first_angle_question": None, "first_angle_failure": None, "video_cost_usd": None,
            "is_writing_post": False,
            "is_posting": False,
            "youtube_address": None,
            "posting_failure_reason": None,
            "in_issues": False,
            "note": None,
            "note_addressed": False,
        }  # fmt: skip
        assert without_times(client.get(f"/briefs/{brief_id}").json()["card"]) == expected
        assert without_times(self.list_card(client, brief_id)) == expected

    def test_a_judged_insufficient_brief_failed_its_checks(
        self, client: TestClient, migrated_engine: sa.Engine
    ) -> None:
        brief_id = seed_gated(migrated_engine, insufficient=True)
        expected = {
            "column": "issues", "state": "failed_checks", "step": None,
            "reason": "Too few facts passed fact-checking (8 needed)", "fact_count": None,
            "angle_question": None, "angle_source": None, "angle_attempt": None,
            "first_angle_question": None, "first_angle_failure": None, "video_cost_usd": None,
            "is_writing_post": False,
            "is_posting": False,
            "youtube_address": None,
            "posting_failure_reason": None,
            "in_issues": True,
            "note": None,
            "note_addressed": False,
        }  # fmt: skip
        assert without_times(client.get(f"/briefs/{brief_id}").json()["card"]) == expected
        assert without_times(self.list_card(client, brief_id)) == expected

    def test_a_brief_that_failed_the_format_check(
        self, client: TestClient, migrated_engine: sa.Engine
    ) -> None:
        brief_id = seed_validated_brief(migrated_engine)
        card = client.get(f"/briefs/{brief_id}").json()["card"]
        assert (card["state"], card["reason"], card["fact_count"]) == (
            "failed_checks", "Failed the format check", 8,
        )  # fmt: skip
        assert self.list_card(client, brief_id) == card

    def test_an_error_brief_never_shows_its_raw_detail(
        self, client: TestClient, migrated_engine: sa.Engine
    ) -> None:
        with session_factory(migrated_engine)() as db:
            brief_id = create_running_brief(db, topic="t", origin="api", forced=False)
            finish_brief(
                db, brief_id, status="error", passed=None, brief=None,
                error_detail="internal: KeyError", rulebook_version=None, pins=PINS,
            )  # fmt: skip
        card = self.list_card(client, brief_id)
        assert without_times(card) == {
            "column": "issues", "state": "couldnt_finish", "step": None,
            "reason": "Something went wrong", "fact_count": None,
            "angle_question": None, "angle_source": None, "angle_attempt": None,
            "first_angle_question": None, "first_angle_failure": None, "video_cost_usd": None,
            "is_writing_post": False,
            "is_posting": False,
            "youtube_address": None,
            "posting_failure_reason": None,
            "in_issues": True,
            "note": None,
            "note_addressed": False,
        }  # fmt: skip

    def test_a_running_brief_shows_its_question_on_the_card_and_summary(
        self, client: TestClient, migrated_engine: sa.Engine
    ) -> None:
        brief_id = client.post("/briefs", json={"topic": "why do cats purr?"}).json()["id"]
        with session_factory(migrated_engine)() as db:
            assert set_angle(db, brief_id, "why do cats purr?", "owner", 1)
        detail = client.get(f"/briefs/{brief_id}").json()
        listed = next(i for i in client.get("/briefs").json()["items"] if i["id"] == brief_id)
        for shown in (detail, listed):
            assert (shown["angle_question"], shown["angle_source"]) == (
                "why do cats purr?", "owner",
            )  # fmt: skip
            assert (shown["card"]["angle_question"], shown["card"]["angle_source"]) == (
                "why do cats purr?", "owner",
            )  # fmt: skip

    def test_a_brief_short_of_facts_names_its_question(
        self, client: TestClient, migrated_engine: sa.Engine
    ) -> None:
        with session_factory(migrated_engine)() as db:
            brief_id = create_running_brief(db, topic="Spanish election", origin="api",
                                            forced=False)  # fmt: skip
            set_angle(db, brief_id, "Why was the election called early?", "simone", 1)
            finish_brief(
                db, brief_id, status="insufficient", passed=None, brief=None,
                error_detail="5 claims extracted (needs 8)", rulebook_version=None, pins=PINS,
            )  # fmt: skip
        card = self.list_card(client, brief_id)
        assert isinstance(card, dict)
        assert (card["state"], card["reason"]) == (
            "couldnt_finish", "Not enough facts to answer: Why was the election called early?",
        )  # fmt: skip

    def test_a_second_angle_shows_its_attempt_and_the_first_angle_on_summary_and_card(
        self, client: TestClient, migrated_engine: sa.Engine
    ) -> None:
        first, second = "Who won the 1923 vote?", "Why was the election called early?"
        with session_factory(migrated_engine)() as db:
            brief_id = create_running_brief(db, topic="Spanish election", origin="api",
                                            forced=False)  # fmt: skip
            set_angle(db, brief_id, first, "simone", 1)
            assert set_second_angle(db, brief_id, second, first, "Not enough facts found")
        detail = client.get(f"/briefs/{brief_id}").json()
        listed = next(i for i in client.get("/briefs").json()["items"] if i["id"] == brief_id)
        expected = {
            "angle_question": second, "angle_source": "simone", "angle_attempt": 2,
            "first_angle_question": first, "first_angle_failure": "Not enough facts found",
        }  # fmt: skip
        for shown in (detail, listed):
            assert {key: shown[key] for key in expected} == expected
            assert {key: shown["card"][key] for key in expected} == expected

    def test_the_list_counts_facts_in_the_database_without_reading_the_document(
        self, client: TestClient, migrated_engine: sa.Engine
    ) -> None:
        brief_id = seed_gated(migrated_engine)
        with session_factory(migrated_engine)() as db:
            # Not a valid brief document: only a database count can read it.
            db.execute(
                sa.text("""UPDATE briefs SET brief = '{"claims": [1, 2, 3]}' WHERE id = :id"""),
                {"id": brief_id},
            )
            db.commit()
        card = self.list_card(client, brief_id)
        assert isinstance(card, dict)
        assert card["fact_count"] == 3


class TestCors:
    BOARD = "http://localhost:5173"

    def test_a_preflight_from_the_board_is_allowed(self, client: TestClient) -> None:
        response = client.options(
            "/briefs",
            headers={
                "Origin": self.BOARD,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == self.BOARD
        assert "POST" in response.headers["access-control-allow-methods"]

    def test_the_board_can_read_the_list(self, client: TestClient) -> None:
        response = client.get("/briefs", headers={"Origin": self.BOARD})
        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == self.BOARD

    def test_the_board_opened_at_127_0_0_1_is_allowed_by_default(self, client: TestClient) -> None:
        board = "http://127.0.0.1:5173"
        response = client.get("/briefs", headers={"Origin": board})
        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == board

    def test_another_origin_is_not_allowed(self, client: TestClient) -> None:
        response = client.get("/briefs", headers={"Origin": "https://evil.example.com"})
        assert "access-control-allow-origin" not in response.headers
        preflight = client.options(
            "/briefs",
            headers={
                "Origin": "https://evil.example.com",
                "Access-Control-Request-Method": "POST",
            },
        )
        assert preflight.status_code == 400
        assert "access-control-allow-origin" not in preflight.headers

    def test_the_allowed_origins_come_from_settings(
        self, session: object, migrated_engine: sa.Engine
    ) -> None:
        settings = replace(make_settings(), cors_origins=("https://board.example.com",))
        app = create_app(
            settings=settings,
            session_factory=session_factory(migrated_engine),
            runner=noop_runner,
            script_writer=noop_script_writer,
        )
        with TestClient(app) as client:
            allowed = client.get("/briefs", headers={"Origin": "https://board.example.com"})
            local = client.get("/briefs", headers={"Origin": self.BOARD})
        assert allowed.headers["access-control-allow-origin"] == "https://board.example.com"
        assert "access-control-allow-origin" not in local.headers


def test_unknown_route_uses_error_shape(client: TestClient) -> None:
    response = client.get("/nope")
    assert response.status_code == 404
    assert set(response.json()) == {"error"}


ERROR_BODY = {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorOut"}}}


class TestOpenApi:
    """The published OpenAPI document lists the error responses the server really sends."""

    def responses(self, client: TestClient, path: str, method: str) -> dict[str, JsonValue]:
        operation = client.get("/openapi.json").json()["paths"][path][method]
        responses: dict[str, JsonValue] = operation["responses"]
        return responses

    def test_post_briefs_declares_400_and_503_as_error_bodies(self, client: TestClient) -> None:
        responses = self.responses(client, "/briefs", "post")
        assert set(responses) == {"202", "400", "503"}
        for code in ("400", "503"):
            error = responses[code]
            assert isinstance(error, dict)
            assert error["content"] == ERROR_BODY

    def test_get_briefs_declares_400_as_an_error_body(self, client: TestClient) -> None:
        responses = self.responses(client, "/briefs", "get")
        assert set(responses) == {"200", "400"}
        error = responses["400"]
        assert isinstance(error, dict)
        assert error["content"] == ERROR_BODY

    def test_get_one_brief_declares_404(self, client: TestClient) -> None:
        assert set(self.responses(client, "/briefs/{brief_id}", "get")) == {"200", "404"}

    def test_the_never_sent_422_and_its_schemas_are_gone(self, client: TestClient) -> None:
        response = client.get("/openapi.json")
        document = response.json()
        assert '"422"' not in response.text
        assert "HTTPValidationError" not in response.text
        assert "ValidationError" not in document["components"]["schemas"]
        assert "ErrorOut" in document["components"]["schemas"]


# --- the brief document: the question and its answer (schema v3/v4) ----------------------------


def test_the_brief_document_carries_the_question_its_source_and_the_answer() -> None:
    document = make_brief().model_dump(mode="json")
    document.update(
        angle=None,
        angle_question="Why do we procrastinate?",
        angle_source="owner",
        answer={"text": "An answer.", "claim_ids": ["C1"]},
    )
    shown = brief_doc(GatedBrief.model_validate(document), [])
    assert shown.angle is None
    assert (shown.angle_question, shown.angle_source) == ("Why do we procrastinate?", "owner")
    assert shown.answer is not None and shown.answer.text == "An answer."
    assert shown.answer_is_checked is False


def test_the_brief_document_says_when_the_answer_was_checked_and_each_facts_job() -> None:
    document = make_brief().model_dump(mode="json")
    document.update(answer={"text": "An answer.", "claim_ids": ["C1"]}, answer_is_checked=True)
    document["claims"][0]["job"] = "proves"
    shown = brief_doc(GatedBrief.model_validate(document), [])
    assert shown.answer_is_checked is True
    assert [claim.job for claim in shown.claims[:2]] == ["proves", None]


def test_an_old_brief_document_shows_its_angle_and_no_question() -> None:
    shown = brief_doc(GatedBrief.model_validate(make_brief().model_dump(mode="json")), [])
    assert shown.angle is not None
    assert (shown.angle_question, shown.angle_source, shown.answer) == (None, None, None)
