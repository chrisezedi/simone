"""Retry on a failed research card (``POST /briefs/{id}/retry``): a fresh research run on the same
topic takes the failed card's place on the board. The failed brief stays in the database, with
its verdicts, for judge calibration."""

from collections.abc import Iterator

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from core.db.briefs_repo import Origin, complete_brief, create_running_brief, finish_brief
from core.db.connection import session_factory
from tests.api.test_briefs_api import PINS, client_for, wait_until
from tests.db.test_briefs_repo import make_brief

TOPIC = "Why people fear the congo river"


class BriefsOnTestDatabase:
    """Makes briefs whose cards are in each state, on the migrated test database."""

    def __init__(self, engine: sa.Engine) -> None:
        self.sessions = session_factory(engine)

    def running_brief(self, origin: Origin = "api") -> str:
        with self.sessions() as session:
            return create_running_brief(session, topic=TOPIC, origin=origin, forced=False)

    def failed_checks_brief(self, origin: Origin = "api") -> str:
        """Research finished but the brief didn't pass its checks: a Failed checks card."""
        brief_id = self.running_brief(origin)
        with self.sessions() as session:
            complete_brief(
                session, brief_id, brief=make_brief(), passed=False, verdicts=[],
                rulebook_version=1, pins=PINS,
            )  # fmt: skip
        return brief_id

    def couldnt_finish_brief(self) -> str:
        """A service failed during research: a Couldn't finish card."""
        brief_id = self.running_brief()
        with self.sessions() as session:
            finish_brief(
                session, brief_id, status="error", passed=None, brief=None,
                error_detail="exa: http (500)", rulebook_version=None, pins=PINS,
            )  # fmt: skip
        return brief_id

    def passed_brief(self) -> str:
        brief_id = self.running_brief()
        with self.sessions() as session:
            complete_brief(
                session, brief_id, brief=make_brief(), passed=True, verdicts=[],
                rulebook_version=1, pins=PINS,
            )  # fmt: skip
        return brief_id

    def topic_of(self, brief_id: str) -> str:
        with self.sessions() as session:
            return str(
                session.execute(
                    sa.text("SELECT topic FROM briefs WHERE id = :id"), {"id": brief_id}
                ).scalar_one()
            )


@pytest.fixture
def briefs(session: object, migrated_engine: sa.Engine) -> BriefsOnTestDatabase:
    return BriefsOnTestDatabase(migrated_engine)


@pytest.fixture
def client(briefs: BriefsOnTestDatabase, migrated_engine: sa.Engine) -> Iterator[TestClient]:
    with client_for(migrated_engine) as test_client:
        yield test_client


def board_ids(client: TestClient) -> list[str]:
    return [item["id"] for item in client.get("/briefs").json()["items"]]


class TestRetryResearch:
    @pytest.mark.parametrize(
        ("make_failed", "failed_state"),
        [("failed_checks_brief", "failed_checks"), ("couldnt_finish_brief", "couldnt_finish")],
    )
    def test_a_failed_card_is_replaced_by_a_fresh_run_on_the_same_topic(
        self,
        briefs: BriefsOnTestDatabase,
        migrated_engine: sa.Engine,
        make_failed: str,
        failed_state: str,
    ) -> None:
        failed_id: str = getattr(briefs, make_failed)()
        researched: list[tuple[str, str]] = []

        def runner(brief_id: str, topic: str) -> None:
            researched.append((brief_id, topic))

        with client_for(migrated_engine, runner=runner) as client:
            assert client.get(f"/briefs/{failed_id}").json()["card"]["state"] == failed_state
            response = client.post(f"/briefs/{failed_id}/retry")
            assert response.status_code == 202
            body = response.json()
            assert body["status"] == "running"
            new_id = body["id"]
            assert new_id != failed_id
            assert wait_until(lambda: researched == [(new_id, TOPIC)])
            assert board_ids(client) == [new_id]  # the failed card left the board
            # The failed brief is still there for anyone who asks for it by id.
            assert client.get(f"/briefs/{failed_id}").status_code == 200
        assert briefs.topic_of(new_id) == TOPIC

    def test_unknown_brief_is_404(self, client: TestClient) -> None:
        response = client.post("/briefs/b_missing/retry")
        assert response.status_code == 404
        assert response.json() == {"error": "not found"}

    @pytest.mark.parametrize(
        ("kind", "message"),
        [
            ("experiment", "This brief came from an experiment; it isn't on the board"),
            ("running", "This brief's research is still running"),
            ("passed", "This brief passed its checks, so there's nothing to retry"),
            ("retried", "This brief was already retried"),
        ],
    )
    def test_refusals_are_409_with_a_plain_message(
        self, briefs: BriefsOnTestDatabase, client: TestClient, kind: str, message: str
    ) -> None:
        if kind == "experiment":
            brief_id = briefs.failed_checks_brief(origin="experiment")
        elif kind == "running":
            brief_id = briefs.running_brief()
        elif kind == "passed":
            brief_id = briefs.passed_brief()
        else:
            brief_id = briefs.failed_checks_brief()
            assert client.post(f"/briefs/{brief_id}/retry").status_code == 202
        response = client.post(f"/briefs/{brief_id}/retry")
        assert response.status_code == 409
        assert response.json() == {"error": message}
