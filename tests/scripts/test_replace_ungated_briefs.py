"""The replace_ungated_briefs command: what it selects, that a dry run changes nothing, and what
--apply marks and submits. A fake API stands in for the running server; the database is the
test database."""

import json
from collections.abc import Callable
from dataclasses import dataclass, field

import httpx2
import pytest
import sqlalchemy as sa
from sqlmodel import Session

from scripts.replace_ungated_briefs import ApiError, BriefsApi, HttpBriefsApi, main
from simone.config import ConfigError
from simone.db.briefs_repo import (
    Origin,
    Pins,
    StepPin,
    complete_brief,
    create_running_brief,
    get_brief,
)
from simone.db.connection import SessionFactory, session_factory
from tests.db.test_briefs_repo import gated_brief, judge_row, judged, make_brief

PINS = Pins(steps={"plan": StepPin(model="m", provider="p")})


@pytest.fixture
def factory(session: Session, migrated_engine: sa.Engine) -> SessionFactory:
    """Session factory on the test database (the ``session`` fixture empties the tables)."""
    del session
    return session_factory(migrated_engine)


def complete(
    factory: SessionFactory,
    topic: str,
    *,
    origin: Origin = "api",
    passed: bool = True,
    gated: bool = False,
) -> str:
    with factory() as db:
        brief_id = create_running_brief(db, topic=topic, origin=origin, forced=False)
        complete_brief(
            db, brief_id, brief=gated_brief() if gated else make_brief(), passed=passed,
            verdicts=[], rulebook_version=1, pins=PINS,
            judged=judged([judge_row("M3", "C1")]) if gated else None,
        )  # fmt: skip
    return brief_id


def passed_of(factory: SessionFactory, brief_id: str) -> bool | None:
    with factory() as db:
        record = get_brief(db, brief_id)
    assert record is not None
    return record.passed


@dataclass
class FakeApi:
    """Records submitted topics; fails the check, or a listed topic, when told to."""

    down: bool = False
    failing: set[str] = field(default_factory=set)
    checked: int = 0
    submitted: list[str] = field(default_factory=list)
    ports: list[int] = field(default_factory=list)

    def check(self) -> None:
        self.checked += 1
        if self.down:
            raise ApiError("connection refused")

    def submit(self, topic: str) -> str:
        if topic in self.failing:
            raise ApiError("http 503")
        self.submitted.append(topic)
        return f"b_new{len(self.submitted)}"

    def factory(self, port: int) -> BriefsApi:
        self.ports.append(port)
        return self


def never_api(port: int) -> BriefsApi:
    raise AssertionError("a dry run must not build the API client")


def run(
    factory: SessionFactory, argv: list[str], api: Callable[[int], BriefsApi] = never_api
) -> int:
    return main(argv, sessions=lambda: factory, api=api)


@pytest.fixture
def mixed(factory: SessionFactory) -> dict[str, str]:
    """Two ungated passed API briefs on one topic, one on another, and briefs to leave alone."""
    return {
        "nino1": complete(factory, "El nino"),
        "nino2": complete(factory, "El nino"),
        "bees": complete(factory, "Why bees dance"),
        "experiment": complete(factory, "Experiment topic", origin="experiment"),
        "failed": complete(factory, "Failed topic", passed=False),
        "gated": complete(factory, "Gated topic", gated=True),
    }


def test_dry_run_lists_the_briefs_and_topics_and_changes_nothing(
    factory: SessionFactory, mixed: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(factory, []) == 0
    out = capsys.readouterr().out
    for key in ("nino1", "nino2", "bees"):
        assert mixed[key] in out
    for key in ("experiment", "failed", "gated"):
        assert mixed[key] not in out
    assert "3 API brief(s) passed before the gate" in out
    assert "2 topic(s) to submit again" in out
    assert "Dry run: nothing changed" in out
    assert all(passed_of(factory, mixed[k]) is True for k in ("nino1", "nino2", "bees"))


def test_apply_marks_the_briefs_not_passed_and_submits_each_distinct_topic_once(
    factory: SessionFactory, mixed: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    api = FakeApi()
    assert run(factory, ["--apply", "--port", "8123"], api.factory) == 0
    assert api.ports == [8123]
    assert api.checked == 1
    assert api.submitted == ["El nino", "Why bees dance"]
    for key in ("nino1", "nino2", "bees"):
        assert passed_of(factory, mixed[key]) is False
    for key in ("experiment", "gated"):
        assert passed_of(factory, mixed[key]) is True
    out = capsys.readouterr().out
    assert "marked 3 brief(s) not passed" in out
    assert "submitted 'El nino': b_new1" in out


def test_apply_with_the_api_down_changes_nothing_and_exits_2(
    factory: SessionFactory, mixed: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    api = FakeApi(down=True)
    assert run(factory, ["--apply"], api.factory) == 2
    assert api.ports == [8000]
    assert api.submitted == []
    assert passed_of(factory, mixed["nino1"]) is True
    assert "API not reachable" in capsys.readouterr().out


def test_a_topic_that_fails_to_submit_is_listed_and_exits_2(
    factory: SessionFactory, mixed: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    api = FakeApi(failing={"El nino"})
    assert run(factory, ["--apply"], api.factory) == 2
    assert api.submitted == ["Why bees dance"]
    assert passed_of(factory, mixed["nino1"]) is False  # already marked; submit it by hand
    out = capsys.readouterr().out
    assert "not submitted: 'El nino'" in out


def test_nothing_to_do_exits_0_without_the_api(
    factory: SessionFactory, capsys: pytest.CaptureFixture[str]
) -> None:
    complete(factory, "Gated topic", gated=True)
    assert run(factory, ["--apply"]) == 0
    assert "Nothing to do" in capsys.readouterr().out


def test_a_second_apply_finds_nothing(factory: SessionFactory, mixed: dict[str, str]) -> None:
    api = FakeApi()
    assert run(factory, ["--apply"], api.factory) == 0
    assert run(factory, ["--apply"], api.factory) == 0
    assert api.submitted == ["El nino", "Why bees dance"]


def test_missing_database_settings_exit_2(capsys: pytest.CaptureFixture[str]) -> None:
    def no_database() -> SessionFactory:
        raise ConfigError("missing required environment variable DATABASE_URL")

    assert main([], sessions=no_database, api=never_api) == 2
    assert "DATABASE_URL" in capsys.readouterr().out


def test_an_unreachable_database_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    engine = sa.create_engine("postgresql+psycopg://nobody@127.0.0.1:9/none")
    assert main([], sessions=lambda: session_factory(engine), api=never_api) == 2
    assert "database unreachable" in capsys.readouterr().out


# --- the real API client, over a mock transport -------------------------------------------


def http_api(handler: Callable[[httpx2.Request], httpx2.Response]) -> HttpBriefsApi:
    client = httpx2.Client(
        base_url="http://127.0.0.1:8000", transport=httpx2.MockTransport(handler)
    )
    return HttpBriefsApi(client)


def test_submit_posts_the_topic_and_returns_the_new_id() -> None:
    seen: list[tuple[str, str, bytes]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append((request.method, str(request.url), request.content))
        return httpx2.Response(202, json={"id": "b_1", "status": "running"})

    assert http_api(handler).submit("El nino") == "b_1"
    [(method, url, body)] = seen
    assert (method, url) == ("POST", "http://127.0.0.1:8000/briefs")
    assert json.loads(body) == {"topic": "El nino"}


def test_check_reads_one_listed_brief() -> None:
    seen: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(str(request.url))
        return httpx2.Response(200, json={"items": [], "next_cursor": None})

    http_api(handler).check()
    assert seen == ["http://127.0.0.1:8000/briefs?limit=1"]


@pytest.mark.parametrize("status", [400, 503])
def test_a_refused_submit_is_an_api_error(status: int) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(status, json={"error": "no"})

    with pytest.raises(ApiError, match=f"http {status}"):
        http_api(handler).submit("El nino")


def test_a_connection_failure_is_an_api_error() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    with pytest.raises(ApiError, match="ConnectError"):
        http_api(handler).check()
