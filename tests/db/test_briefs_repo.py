"""Tests for the briefs repository against the real test database."""

import re
import time
from datetime import UTC, datetime
from typing import Literal

import psycopg
import pytest
from psycopg.rows import TupleRow

from simone.db.briefs_repo import (
    BriefRecord,
    Pins,
    Status,
    StepPin,
    VerdictRow,
    create_running_brief,
    finish_brief,
    get_brief,
    insert_verdicts,
    list_briefs,
    new_brief_id,
    set_topic_type,
)
from simone.pipeline.schemas import Brief, Cited, Claim, KeyPoint, Quote, Source

Conn = psycopg.Connection[TupleRow]

PINS = Pins(steps={"plan": StepPin(model="m", provider="p")}, embedding_model=None)


def make_brief() -> Brief:
    return Brief(
        topic="why we procrastinate",
        topic_type="evergreen",
        researched_at=datetime(2026, 11, 24, 12, 0, tzinfo=UTC),
        summary=Cited(text="s", claim_ids=["C1"]),
        angle=Cited(text="a", claim_ids=["C1"]),
        claims=[
            Claim(
                id=f"C{n}",
                text=f"claim {n}",
                quotes=[Quote(source_id="S1", text="some quote")],
                source_ids=["S1"],
                support="single_source",
                disputed=False,
                hook_potential=False,
            )
            for n in range(1, 9)
        ],
        key_points=[KeyPoint(id=f"K{n}", text="p", claim_ids=["C1"]) for n in range(1, 6)],
        caveats=[],
        sources=[
            Source(id="S1", title="t", url="https://e.com/a", publisher="e.com"),
        ],
    )


def new_brief(conn: Conn, topic: str = "topic", origin: str = "api") -> str:
    if origin == "experiment":
        return create_running_brief(conn, topic=topic, origin="experiment", forced=False)
    return create_running_brief(conn, topic=topic, origin="api", forced=False)


def row(conn: Conn, brief_id: str) -> tuple[str, bool | None, bool, int]:
    result = conn.execute(
        "SELECT status::text, passed, heartbeat_at IS NOT NULL, schema_version "
        "FROM briefs WHERE id = %s",
        (brief_id,),
    ).fetchone()
    assert result is not None
    return result[0], result[1], result[2], result[3]


def events(conn: Conn, brief_id: str) -> list[str]:
    rows = conn.execute(
        "SELECT kind FROM brief_events WHERE brief_id = %s ORDER BY id", (brief_id,)
    ).fetchall()
    return [str(r[0]) for r in rows]


def updated_at(conn: Conn, brief_id: str) -> datetime:
    result = conn.execute("SELECT updated_at FROM briefs WHERE id = %s", (brief_id,)).fetchone()
    assert result is not None
    value = result[0]
    assert isinstance(value, datetime)
    return value


class TestNewBriefId:
    def test_format(self) -> None:
        assert re.fullmatch(r"b_[0-9A-HJKMNP-TV-Z]{26}", new_brief_id())

    def test_ids_sort_by_creation_order(self) -> None:
        ids = [new_brief_id() for _ in range(200)]
        assert ids == sorted(ids)
        assert len(set(ids)) == 200

    def test_ids_sort_across_milliseconds(self) -> None:
        first = new_brief_id()
        time.sleep(0.01)
        assert new_brief_id() > first


class TestCreateRunningBrief:
    def test_inserts_running_row_and_created_event(self, conn: Conn) -> None:
        brief_id = create_running_brief(
            conn, topic="why we procrastinate", origin="api", forced=False
        )

        assert re.fullmatch(r"b_[0-9A-HJKMNP-TV-Z]{26}", brief_id)
        status, passed, has_heartbeat, schema_version = row(conn, brief_id)
        assert (status, passed, has_heartbeat, schema_version) == ("running", None, True, 1)
        assert events(conn, brief_id) == ["created"]

    def test_origin_is_stored_as_given(self, conn: Conn) -> None:
        brief_id = new_brief(conn, origin="experiment")
        record = get_brief(conn, brief_id)
        assert record is not None
        assert record.origin == "experiment"


class TestSetTopicType:
    def test_sets_on_running_brief(self, conn: Conn) -> None:
        brief_id = new_brief(conn)
        before = updated_at(conn, brief_id)

        assert set_topic_type(conn, brief_id, "current") is True

        record = get_brief(conn, brief_id)
        assert record is not None
        assert record.topic_type == "current"
        assert updated_at(conn, brief_id) > before

    def test_guarded_on_non_running(self, conn: Conn) -> None:
        brief_id = new_brief(conn)
        finish_brief(
            conn, brief_id, status="error", passed=None, brief=None,
            error_detail="boom", rulebook_version=None, pins=PINS,
        )  # fmt: skip

        assert set_topic_type(conn, brief_id, "current") is False

        record = get_brief(conn, brief_id)
        assert record is not None
        assert record.topic_type is None

    def test_unknown_id_returns_false(self, conn: Conn) -> None:
        assert set_topic_type(conn, "b_missing", "current") is False


class TestFinishBrief:
    def test_complete_stores_brief_and_event(self, conn: Conn) -> None:
        brief_id = new_brief(conn)
        before = updated_at(conn, brief_id)
        brief = make_brief()

        ok = finish_brief(
            conn, brief_id, status="complete", passed=True, brief=brief,
            error_detail=None, rulebook_version=1, pins=PINS,
        )  # fmt: skip

        assert ok is True
        record = get_brief(conn, brief_id)
        assert record is not None
        assert record.status == "complete"
        assert record.passed is True
        assert record.brief == brief
        assert record.rulebook_version == 1
        assert record.pins == PINS
        assert record.error_detail is None
        assert updated_at(conn, brief_id) > before
        assert events(conn, brief_id) == ["created", "status_changed"]
        stored = conn.execute(
            "SELECT jsonb_typeof(brief), heartbeat_at IS NULL FROM briefs WHERE id = %s",
            (brief_id,),
        ).fetchone()
        assert stored == ("object", True)

    @pytest.mark.parametrize("status", ["insufficient", "error"])
    def test_non_complete_stores_error_detail(
        self, conn: Conn, status: Literal["insufficient", "error"]
    ) -> None:
        brief_id = new_brief(conn)

        ok = finish_brief(
            conn,
            brief_id,
            status=status,
            passed=None,
            brief=None,
            error_detail="6 verified claims (needs 8)",
            rulebook_version=None,
            pins=PINS,
        )

        assert ok is True
        record = get_brief(conn, brief_id)
        assert record is not None
        assert record.status == status
        assert record.passed is None
        assert record.brief is None
        assert record.error_detail is not None

    def test_returns_false_and_changes_nothing_when_not_running(self, conn: Conn) -> None:
        brief_id = new_brief(conn)
        assert finish_brief(
            conn, brief_id, status="error", passed=None, brief=None,
            error_detail="first", rulebook_version=None, pins=PINS,
        )  # fmt: skip
        before = updated_at(conn, brief_id)

        ok = finish_brief(
            conn, brief_id, status="complete", passed=True, brief=make_brief(),
            error_detail=None, rulebook_version=1, pins=PINS,
        )  # fmt: skip

        assert ok is False
        record = get_brief(conn, brief_id)
        assert record is not None
        assert (record.status, record.error_detail, record.brief) == ("error", "first", None)
        assert updated_at(conn, brief_id) == before
        assert events(conn, brief_id) == ["created", "status_changed"]

    def test_unknown_id_returns_false(self, conn: Conn) -> None:
        assert not finish_brief(
            conn, "b_missing", status="error", passed=None, brief=None,
            error_detail="x", rulebook_version=None, pins=PINS,
        )  # fmt: skip

    def test_check_rejects_complete_without_passed(self, conn: Conn) -> None:
        brief_id = new_brief(conn)
        with pytest.raises(psycopg.errors.CheckViolation):
            finish_brief(
                conn, brief_id, status="complete", passed=None, brief=make_brief(),
                error_detail=None, rulebook_version=1, pins=PINS,
            )  # fmt: skip
        assert row(conn, brief_id)[0] == "running"
        assert events(conn, brief_id) == ["created"]

    def test_check_rejects_complete_without_brief(self, conn: Conn) -> None:
        brief_id = new_brief(conn)
        with pytest.raises(psycopg.errors.CheckViolation):
            finish_brief(
                conn, brief_id, status="complete", passed=True, brief=None,
                error_detail=None, rulebook_version=1, pins=PINS,
            )  # fmt: skip
        assert events(conn, brief_id) == ["created"]

    def test_check_rejects_running_without_heartbeat(self, conn: Conn) -> None:
        brief_id = new_brief(conn)
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("UPDATE briefs SET heartbeat_at = NULL WHERE id = %s", (brief_id,))

    def test_check_rejects_passed_on_non_complete(self, conn: Conn) -> None:
        brief_id = new_brief(conn)
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "UPDATE briefs SET status = 'error', passed = %s WHERE id = %s",
                (True, brief_id),
            )


class TestVerdicts:
    def test_insert_and_get(self, conn: Conn) -> None:
        brief_id = new_brief(conn)
        verdicts = [
            VerdictRow(
                criterion="M1", source="code", claim_id=None, verdict="pass",
                reason=None, rulebook_version=1,
            ),
            VerdictRow(
                criterion="M3", source="code", claim_id="C1", verdict="fail",
                reason="not_found", rulebook_version=1,
            ),
        ]  # fmt: skip

        insert_verdicts(conn, brief_id, verdicts)

        record = get_brief(conn, brief_id)
        assert record is not None
        assert record.verdicts == verdicts

    def test_insert_nothing_is_fine(self, conn: Conn) -> None:
        insert_verdicts(conn, new_brief(conn), [])

    def test_check_rejects_unknown_criterion(self, conn: Conn) -> None:
        brief_id = new_brief(conn)
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO verdicts (brief_id, criterion, source, verdict, rulebook_version) "
                "VALUES (%s, 'M4', 'code', 'pass', 1)",
                (brief_id,),
            )


class TestGetBrief:
    def test_missing_returns_none(self, conn: Conn) -> None:
        assert get_brief(conn, "b_missing") is None

    def test_running_brief_has_no_verdicts(self, conn: Conn) -> None:
        record = get_brief(conn, new_brief(conn, topic="abc"))
        assert isinstance(record, BriefRecord)
        assert (record.topic, record.status, record.verdicts) == ("abc", "running", [])


class TestListBriefs:
    def test_newest_first_and_default_origin(self, conn: Conn) -> None:
        first = new_brief(conn, "one")
        second = new_brief(conn, "two")
        new_brief(conn, "exp", origin="experiment")

        page = list_briefs(conn, status=None, passed=None, origin="api", limit=50, cursor=None)

        assert [item.id for item in page.items] == [second, first]
        assert page.next_cursor is None

    def test_origin_filter(self, conn: Conn) -> None:
        new_brief(conn, "one")
        exp = new_brief(conn, "exp", origin="experiment")

        page = list_briefs(
            conn, status=None, passed=None, origin="experiment", limit=50, cursor=None
        )

        assert [item.id for item in page.items] == [exp]

    def test_status_and_passed_filters(self, conn: Conn) -> None:
        running = new_brief(conn, "running")
        done = new_brief(conn, "done")
        failed = new_brief(conn, "failed")
        errored = new_brief(conn, "errored")
        finish_brief(
            conn, done, status="complete", passed=True, brief=make_brief(),
            error_detail=None, rulebook_version=1, pins=PINS,
        )  # fmt: skip
        finish_brief(
            conn, failed, status="complete", passed=False, brief=make_brief(),
            error_detail=None, rulebook_version=1, pins=PINS,
        )  # fmt: skip
        finish_brief(
            conn, errored, status="error", passed=None, brief=None,
            error_detail="x", rulebook_version=None, pins=PINS,
        )  # fmt: skip

        def ids(status: Status | None, passed: bool | None) -> list[str]:
            page = list_briefs(
                conn, status=status, passed=passed, origin="api", limit=50, cursor=None
            )
            return [item.id for item in page.items]

        assert ids("running", None) == [running]
        assert ids("complete", None) == [failed, done]
        assert ids("complete", True) == [done]
        assert ids("complete", False) == [failed]
        assert ids("error", None) == [errored]
        assert ids(None, True) == [done]

    def test_summary_has_no_brief_or_verdicts(self, conn: Conn) -> None:
        new_brief(conn)
        page = list_briefs(conn, status=None, passed=None, origin="api", limit=50, cursor=None)
        assert "brief" not in type(page.items[0]).model_fields
        assert "verdicts" not in type(page.items[0]).model_fields

    def test_paginates_with_cursor(self, conn: Conn) -> None:
        created = [new_brief(conn, f"t{n}") for n in range(5)]
        newest_first = list(reversed(created))

        page1 = list_briefs(conn, status=None, passed=None, origin="api", limit=2, cursor=None)
        assert [i.id for i in page1.items] == newest_first[:2]
        assert page1.next_cursor is not None

        page2 = list_briefs(
            conn, status=None, passed=None, origin="api", limit=2, cursor=page1.next_cursor
        )
        assert [i.id for i in page2.items] == newest_first[2:4]
        assert page2.next_cursor is not None

        page3 = list_briefs(
            conn, status=None, passed=None, origin="api", limit=2, cursor=page2.next_cursor
        )
        assert [i.id for i in page3.items] == newest_first[4:]
        assert page3.next_cursor is None
