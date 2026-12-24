"""Tests for the briefs repository against the real test database."""

import re
import time
from datetime import UTC, datetime
from typing import Literal

import psycopg
import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from agents.research.pipeline.schemas import (
    Brief,
    Cited,
    Claim,
    GatedBrief,
    KeyPoint,
    Quote,
    Source,
)
from core.db.briefs_repo import (
    PASSED_BEFORE_GATE,
    BriefRecord,
    Judged,
    Pins,
    SourcePage,
    Status,
    StepPin,
    UngatedBrief,
    VerdictRow,
    add_source_pages,
    complete_brief,
    create_running_brief,
    finish_brief,
    get_brief,
    get_brief_by_langfuse_trace_id,
    get_source_pages,
    insert_verdicts,
    interrupt_running_api_briefs,
    list_briefs,
    list_ungated_passed_briefs,
    new_brief_id,
    save_source_pages,
    set_current_step,
    set_langfuse_trace_id,
    set_topic_type,
    unpass_ungated_briefs,
)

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


def new_brief(session: Session, topic: str = "topic", origin: str = "api") -> str:
    if origin == "experiment":
        return create_running_brief(session, topic=topic, origin="experiment", forced=False)
    return create_running_brief(session, topic=topic, origin="api", forced=False)


def row(session: Session, brief_id: str) -> tuple[str, bool | None, bool, int]:
    result = session.execute(
        sa.text(
            "SELECT status::text, passed, heartbeat_at IS NOT NULL, schema_version "
            "FROM briefs WHERE id = :id"
        ),
        {"id": brief_id},
    ).one_or_none()
    assert result is not None
    return result[0], result[1], result[2], result[3]


def events(session: Session, brief_id: str) -> list[str]:
    rows = session.execute(
        sa.text("SELECT kind FROM brief_events WHERE brief_id = :id ORDER BY id"),
        {"id": brief_id},
    ).all()
    return [str(r[0]) for r in rows]


def updated_at(session: Session, brief_id: str) -> datetime:
    result = session.execute(
        sa.text("SELECT updated_at FROM briefs WHERE id = :id"), {"id": brief_id}
    ).one_or_none()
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
    def test_inserts_running_row_and_created_event(self, session: Session) -> None:
        brief_id = create_running_brief(
            session, topic="why we procrastinate", origin="api", forced=False
        )

        assert re.fullmatch(r"b_[0-9A-HJKMNP-TV-Z]{26}", brief_id)
        status, passed, has_heartbeat, schema_version = row(session, brief_id)
        assert (status, passed, has_heartbeat, schema_version) == ("running", None, True, 1)
        assert events(session, brief_id) == ["created"]

    def test_origin_is_stored_as_given(self, session: Session) -> None:
        brief_id = new_brief(session, origin="experiment")
        record = get_brief(session, brief_id)
        assert record is not None
        assert record.origin == "experiment"


class TestSetTopicType:
    def test_sets_on_running_brief(self, session: Session) -> None:
        brief_id = new_brief(session)
        before = updated_at(session, brief_id)

        assert set_topic_type(session, brief_id, "current") is True

        record = get_brief(session, brief_id)
        assert record is not None
        assert record.topic_type == "current"
        assert updated_at(session, brief_id) > before

    def test_guarded_on_non_running(self, session: Session) -> None:
        brief_id = new_brief(session)
        finish_brief(
            session, brief_id, status="error", passed=None, brief=None,
            error_detail="boom", rulebook_version=None, pins=PINS,
        )  # fmt: skip

        assert set_topic_type(session, brief_id, "current") is False

        record = get_brief(session, brief_id)
        assert record is not None
        assert record.topic_type is None

    def test_unknown_id_returns_false(self, session: Session) -> None:
        assert set_topic_type(session, "b_missing", "current") is False


class TestSetLangfuseTraceId:
    def stored(self, session: Session, brief_id: str) -> str | None:
        value: str | None = session.execute(
            sa.text("SELECT langfuse_trace_id FROM briefs WHERE id = :id"), {"id": brief_id}
        ).scalar_one()
        return value

    def test_sets_on_running_brief(self, session: Session) -> None:
        brief_id = new_brief(session)
        before = updated_at(session, brief_id)

        assert set_langfuse_trace_id(session, brief_id, "a" * 32) is True

        assert self.stored(session, brief_id) == "a" * 32
        assert updated_at(session, brief_id) > before

    def test_guarded_on_non_running(self, session: Session) -> None:
        brief_id = new_brief(session)
        finish_brief(
            session, brief_id, status="error", passed=None, brief=None,
            error_detail="boom", rulebook_version=None, pins=PINS,
        )  # fmt: skip

        assert set_langfuse_trace_id(session, brief_id, "a" * 32) is False

        assert self.stored(session, brief_id) is None

    def test_unknown_id_returns_false(self, session: Session) -> None:
        assert set_langfuse_trace_id(session, "b_missing", "a" * 32) is False


class TestGetBriefByLangfuseTraceId:
    def test_finds_the_brief_whose_run_has_the_trace_id(self, session: Session) -> None:
        brief_id = new_brief(session, topic="first topic", origin="experiment")
        other_brief_id = new_brief(session, topic="second topic", origin="experiment")
        set_langfuse_trace_id(session, brief_id, "a" * 32)
        set_langfuse_trace_id(session, other_brief_id, "b" * 32)

        record = get_brief_by_langfuse_trace_id(session, "a" * 32)

        assert record is not None
        assert record.id == brief_id

    def test_an_unknown_trace_id_gives_none(self, session: Session) -> None:
        new_brief(session)

        assert get_brief_by_langfuse_trace_id(session, "c" * 32) is None


def stored_step(session: Session, brief_id: str) -> str | None:
    value: str | None = session.execute(
        sa.text("SELECT current_step FROM briefs WHERE id = :id"), {"id": brief_id}
    ).scalar_one()
    return value


class TestSetCurrentStep:
    def test_sets_on_running_brief_and_shows_on_the_record_and_list(self, session: Session) -> None:
        brief_id = new_brief(session)
        before = updated_at(session, brief_id)

        assert set_current_step(session, brief_id, "planning") is True
        assert set_current_step(session, brief_id, "searching_sources") is True

        assert stored_step(session, brief_id) == "searching_sources"
        assert updated_at(session, brief_id) > before
        record = get_brief(session, brief_id)
        assert record is not None
        assert record.current_step == "searching_sources"
        [item] = list_briefs(session).items
        assert item.current_step == "searching_sources"

    def test_guarded_on_non_running(self, session: Session) -> None:
        brief_id = new_brief(session)
        finish_brief(
            session, brief_id, status="error", passed=None, brief=None,
            error_detail="boom", rulebook_version=None, pins=PINS,
        )  # fmt: skip

        assert set_current_step(session, brief_id, "planning") is False

        assert stored_step(session, brief_id) is None

    def test_unknown_id_returns_false(self, session: Session) -> None:
        assert set_current_step(session, "b_missing", "planning") is False

    @pytest.mark.parametrize("status", ["insufficient", "error"])
    def test_finish_clears_it(
        self, session: Session, status: Literal["insufficient", "error"]
    ) -> None:
        brief_id = new_brief(session)
        set_current_step(session, brief_id, "judging_facts")

        finish_brief(
            session, brief_id, status=status, passed=None, brief=None,
            error_detail="boom", rulebook_version=None, pins=PINS,
        )  # fmt: skip

        assert stored_step(session, brief_id) is None

    def test_complete_clears_it(self, session: Session) -> None:
        brief_id = new_brief(session)
        set_current_step(session, brief_id, "checking_format")

        complete_brief(
            session, brief_id, brief=make_brief(), passed=False, verdicts=[],
            rulebook_version=2, pins=PINS,
        )  # fmt: skip

        assert stored_step(session, brief_id) is None

    def test_database_refuses_a_step_on_a_finished_brief(self, session: Session) -> None:
        brief_id = new_brief(session)
        finish_brief(
            session, brief_id, status="error", passed=None, brief=None,
            error_detail="boom", rulebook_version=None, pins=PINS,
        )  # fmt: skip

        with pytest.raises(IntegrityError):
            session.execute(
                sa.text("UPDATE briefs SET current_step = 'planning' WHERE id = :id"),
                {"id": brief_id},
            )
        session.rollback()


class TestInterruptRunningApiBriefs:
    def test_marks_only_running_api_briefs_with_an_event_each(self, session: Session) -> None:
        first = new_brief(session, "a")
        second = new_brief(session, "b")
        set_current_step(session, second, "judging_facts")
        experiment = new_brief(session, "c", origin="experiment")
        done = new_brief(session, "d")
        finish_brief(
            session, done, status="insufficient", passed=None, brief=None,
            error_detail="no usable sources", rulebook_version=None, pins=PINS,
        )  # fmt: skip

        assert interrupt_running_api_briefs(session, pins=PINS) == [first, second]

        for brief_id in (first, second):
            record = get_brief(session, brief_id)
            assert record is not None
            assert (record.status, record.passed, record.error_detail) == (
                "error", None, "interrupted",
            )  # fmt: skip
            assert record.current_step is None
            assert record.pins == PINS
            assert row(session, brief_id)[2] is False  # heartbeat cleared
            assert events(session, brief_id) == ["created", "status_changed"]
        assert row(session, experiment)[0] == "running"
        finished = get_brief(session, done)
        assert finished is not None
        assert (finished.status, finished.error_detail) == ("insufficient", "no usable sources")

    def test_nothing_running_changes_nothing(self, session: Session) -> None:
        assert interrupt_running_api_briefs(session, pins=PINS) == []


class TestFinishBrief:
    def test_complete_stores_brief_and_event(self, session: Session) -> None:
        brief_id = new_brief(session)
        before = updated_at(session, brief_id)
        brief = make_brief()

        ok = finish_brief(
            session, brief_id, status="complete", passed=True, brief=brief,
            error_detail=None, rulebook_version=1, pins=PINS,
        )  # fmt: skip

        assert ok is True
        record = get_brief(session, brief_id)
        assert record is not None
        assert record.status == "complete"
        assert record.passed is True
        assert record.brief == GatedBrief.model_validate(brief.model_dump())
        assert record.rulebook_version == 1
        assert record.pins == PINS
        assert record.error_detail is None
        assert updated_at(session, brief_id) > before
        assert events(session, brief_id) == ["created", "status_changed"]
        stored = session.execute(
            sa.text("SELECT jsonb_typeof(brief), heartbeat_at IS NULL FROM briefs WHERE id = :id"),
            {"id": brief_id},
        ).one()
        assert tuple(stored) == ("object", True)

    @pytest.mark.parametrize("status", ["insufficient", "error"])
    def test_non_complete_stores_error_detail(
        self, session: Session, status: Literal["insufficient", "error"]
    ) -> None:
        brief_id = new_brief(session)

        ok = finish_brief(
            session,
            brief_id,
            status=status,
            passed=None,
            brief=None,
            error_detail="6 verified claims (needs 8)",
            rulebook_version=None,
            pins=PINS,
        )

        assert ok is True
        record = get_brief(session, brief_id)
        assert record is not None
        assert record.status == status
        assert record.passed is None
        assert record.brief is None
        assert record.error_detail is not None

    def test_returns_false_and_changes_nothing_when_not_running(self, session: Session) -> None:
        brief_id = new_brief(session)
        assert finish_brief(
            session, brief_id, status="error", passed=None, brief=None,
            error_detail="first", rulebook_version=None, pins=PINS,
        )  # fmt: skip
        before = updated_at(session, brief_id)

        ok = finish_brief(
            session, brief_id, status="complete", passed=True, brief=make_brief(),
            error_detail=None, rulebook_version=1, pins=PINS,
        )  # fmt: skip

        assert ok is False
        record = get_brief(session, brief_id)
        assert record is not None
        assert (record.status, record.error_detail, record.brief) == ("error", "first", None)
        assert updated_at(session, brief_id) == before
        assert events(session, brief_id) == ["created", "status_changed"]

    def test_unknown_id_returns_false(self, session: Session) -> None:
        assert not finish_brief(
            session, "b_missing", status="error", passed=None, brief=None,
            error_detail="x", rulebook_version=None, pins=PINS,
        )  # fmt: skip

    def test_check_rejects_complete_without_passed(self, session: Session) -> None:
        brief_id = new_brief(session)
        with pytest.raises(IntegrityError) as excinfo:
            finish_brief(
                session, brief_id, status="complete", passed=None, brief=make_brief(),
                error_detail=None, rulebook_version=1, pins=PINS,
            )  # fmt: skip
        assert isinstance(excinfo.value.orig, psycopg.errors.CheckViolation)
        assert row(session, brief_id)[0] == "running"
        assert events(session, brief_id) == ["created"]

    def test_check_rejects_complete_without_brief(self, session: Session) -> None:
        brief_id = new_brief(session)
        with pytest.raises(IntegrityError) as excinfo:
            finish_brief(
                session, brief_id, status="complete", passed=True, brief=None,
                error_detail=None, rulebook_version=1, pins=PINS,
            )  # fmt: skip
        assert isinstance(excinfo.value.orig, psycopg.errors.CheckViolation)
        assert events(session, brief_id) == ["created"]

    def test_check_rejects_running_without_heartbeat(self, session: Session) -> None:
        brief_id = new_brief(session)
        with pytest.raises(IntegrityError) as excinfo:
            session.execute(
                sa.text("UPDATE briefs SET heartbeat_at = NULL WHERE id = :id"), {"id": brief_id}
            )
        assert isinstance(excinfo.value.orig, psycopg.errors.CheckViolation)

    def test_check_rejects_passed_on_non_complete(self, session: Session) -> None:
        brief_id = new_brief(session)
        with pytest.raises(IntegrityError) as excinfo:
            session.execute(
                sa.text("UPDATE briefs SET status = 'error', passed = :passed WHERE id = :id"),
                {"passed": True, "id": brief_id},
            )
        assert isinstance(excinfo.value.orig, psycopg.errors.CheckViolation)


class TestVerdicts:
    def test_insert_and_get(self, session: Session) -> None:
        brief_id = new_brief(session)
        verdicts = [
            VerdictRow(
                criterion="M1", source="code", claim_id=None, verdict="pass",
                reason=None, rulebook_version=1,
            ),
            VerdictRow(
                criterion="M2", source="code", claim_id="C1", verdict="fail",
                reason="not_found", rulebook_version=1,
            ),
        ]  # fmt: skip

        insert_verdicts(session, brief_id, verdicts)

        record = get_brief(session, brief_id)
        assert record is not None
        assert record.verdicts == verdicts

    def test_insert_nothing_is_fine(self, session: Session) -> None:
        insert_verdicts(session, new_brief(session), [])

    def test_check_rejects_unknown_criterion(self, session: Session) -> None:
        brief_id = new_brief(session)
        with pytest.raises(IntegrityError) as excinfo:
            session.execute(
                sa.text(
                    "INSERT INTO verdicts (brief_id, criterion, source, verdict, rulebook_version) "
                    "VALUES (:id, 'M4', 'code', 'pass', 1)"
                ),
                {"id": brief_id},
            )
        assert isinstance(excinfo.value.orig, psycopg.errors.CheckViolation)


def verdict_count(session: Session, brief_id: str) -> int:
    result = session.execute(
        sa.text("SELECT count(*) FROM verdicts WHERE brief_id = :id"), {"id": brief_id}
    ).scalar_one()
    assert isinstance(result, int)
    return result


def two_verdicts() -> list[VerdictRow]:
    return [
        VerdictRow(
            criterion="M1", source="code", claim_id=None, verdict="pass",
            reason=None, rulebook_version=1,
        ),
        VerdictRow(
            criterion="M2", source="code", claim_id="C1", verdict="fail",
            reason="not_found", rulebook_version=1,
        ),
    ]  # fmt: skip


class TestCompleteBrief:
    def test_writes_status_verdicts_and_event_together(self, session: Session) -> None:
        brief_id = new_brief(session)
        brief = make_brief()
        verdicts = two_verdicts()

        ok = complete_brief(
            session, brief_id, brief=brief, passed=False, verdicts=verdicts,
            rulebook_version=1, pins=PINS,
        )  # fmt: skip

        assert ok is True
        record = get_brief(session, brief_id)
        assert record is not None
        assert (record.status, record.passed, record.rulebook_version) == ("complete", False, 1)
        assert record.brief == GatedBrief.model_validate(brief.model_dump())
        assert record.pins == PINS
        assert record.verdicts == verdicts
        assert events(session, brief_id) == ["created", "status_changed"]
        assert row(session, brief_id)[2] is False  # heartbeat cleared

    def test_returns_false_and_writes_nothing_when_not_running(self, session: Session) -> None:
        brief_id = new_brief(session)
        assert finish_brief(
            session, brief_id, status="error", passed=None, brief=None,
            error_detail="first", rulebook_version=None, pins=PINS,
        )  # fmt: skip

        ok = complete_brief(
            session, brief_id, brief=make_brief(), passed=True, verdicts=two_verdicts(),
            rulebook_version=1, pins=PINS,
        )  # fmt: skip

        assert ok is False
        assert verdict_count(session, brief_id) == 0
        assert events(session, brief_id) == ["created", "status_changed"]
        record = get_brief(session, brief_id)
        assert record is not None
        assert (record.status, record.error_detail) == ("error", "first")

    def test_unknown_id_returns_false(self, session: Session) -> None:
        assert not complete_brief(
            session, "b_missing", brief=make_brief(), passed=True, verdicts=[],
            rulebook_version=1, pins=PINS,
        )  # fmt: skip

    def test_database_failure_rolls_everything_back(self, session: Session) -> None:
        brief_id = new_brief(session)
        # Postgres text cannot hold a NUL character, so this insert fails after the update ran.
        bad = VerdictRow(
            criterion="M1", source="code", claim_id=None, verdict="fail",
            reason="a\x00b", rulebook_version=1,
        )  # fmt: skip

        with pytest.raises(sa.exc.DBAPIError):
            complete_brief(
                session, brief_id, brief=make_brief(), passed=True, verdicts=[bad],
                rulebook_version=1, pins=PINS,
            )  # fmt: skip

        assert row(session, brief_id)[0] == "running"
        assert verdict_count(session, brief_id) == 0
        assert events(session, brief_id) == ["created"]


def judge_row(criterion: Literal["M2", "M3"], claim_id: str, **changes: object) -> VerdictRow:
    row = VerdictRow(
        criterion=criterion, source="judge", claim_id=claim_id, verdict="pass", reason="ok",
        rulebook_version=1, judge_model="anthropic/claude-sonnet-5.5", judge_provider="anthropic",
        prompt_version="simone/judge-true@1",
        judge_sources=[{"url": "https://e.com/a", "title": "t", "line": "l"}],
        outcome="kept", fact={"text": "claim 1", "quotes": [], "source_ids": ["S1"]},
    )  # fmt: skip
    return row.model_copy(update=changes)


def judged(rows: list[VerdictRow]) -> Judged:
    return Judged(
        verdicts=rows,
        event={"judged": 1, "removed": [], "unsure": [], "deleted_elements": []},
        judged_with={"M2": {"model": "typesafe/jev-1.14"}, "M3": {"model": "m"}},
    )


def gated_brief() -> GatedBrief:
    document = make_brief().model_dump(mode="json")
    document.update(summary=None, key_points=[])
    return GatedBrief.model_validate(document)


def event_details(session: Session, brief_id: str) -> list[tuple[str, object]]:
    rows = session.execute(
        sa.text("SELECT kind, detail FROM brief_events WHERE brief_id = :id ORDER BY id"),
        {"id": brief_id},
    ).all()
    return [(str(r[0]), r[1]) for r in rows]


class TestJudgedSaves:
    def test_complete_writes_a_gated_brief_judge_rows_event_and_judged_with_together(
        self, session: Session
    ) -> None:
        brief_id = new_brief(session)
        rows = [judge_row("M2", "C1", judge_model="typesafe/jev-1.14", judge_provider=None,
                          prompt_version=None), judge_row("M3", "C1")]  # fmt: skip
        ok = complete_brief(
            session, brief_id, brief=gated_brief(), passed=True, verdicts=two_verdicts()[:1],
            rulebook_version=1, pins=PINS, judged=judged(rows),
        )  # fmt: skip
        assert ok is True
        record = get_brief(session, brief_id)
        assert record is not None
        assert record.schema_version == 2
        assert record.brief == gated_brief()
        assert record.verdicts == [*two_verdicts()[:1], *rows]
        assert record.judged_with == judged(rows).judged_with
        assert event_details(session, brief_id) == [
            ("created", None),
            ("judged", judged(rows).event),
            ("status_changed", {"from": "running", "to": "complete"}),
        ]

    def test_an_ungated_brief_keeps_schema_v1_and_no_judged_with(self, session: Session) -> None:
        brief_id = new_brief(session)
        complete_brief(
            session, brief_id, brief=make_brief(), passed=True, verdicts=[],
            rulebook_version=1, pins=PINS,
        )  # fmt: skip
        record = get_brief(session, brief_id)
        assert record is not None
        assert (record.schema_version, record.judged_with) == (1, None)
        stored = session.execute(
            sa.text("SELECT judged_with IS NULL FROM briefs WHERE id = :id"), {"id": brief_id}
        ).scalar_one()
        assert stored is True  # SQL NULL, not JSON null

    def test_insufficient_writes_judge_rows_event_and_judged_with_with_the_status(
        self, session: Session
    ) -> None:
        brief_id = new_brief(session)
        rows = [judge_row("M3", "C1", verdict=None, outcome="removed", reason="refused")]
        ok = finish_brief(
            session, brief_id, status="insufficient", passed=None, brief=None,
            error_detail="not enough verified facts", rulebook_version=None, pins=PINS,
            judged=judged(rows),
        )  # fmt: skip
        assert ok is True
        record = get_brief(session, brief_id)
        assert record is not None
        assert (record.status, record.error_detail) == ("insufficient", "not enough verified facts")
        assert record.verdicts == rows
        assert record.judged_with is not None
        assert [kind for kind, _ in event_details(session, brief_id)] == [
            "created", "judged", "status_changed",
        ]  # fmt: skip

    def test_judged_rows_are_not_written_when_the_brief_is_not_running(
        self, session: Session
    ) -> None:
        brief_id = new_brief(session)
        finish_brief(
            session, brief_id, status="error", passed=None, brief=None,
            error_detail="first", rulebook_version=None, pins=PINS,
        )  # fmt: skip
        ok = complete_brief(
            session, brief_id, brief=gated_brief(), passed=True, verdicts=[],
            rulebook_version=1, pins=PINS, judged=judged([judge_row("M3", "C1")]),
        )  # fmt: skip
        assert ok is False
        assert verdict_count(session, brief_id) == 0

    def test_a_judge_row_without_its_fact_snapshot_is_rejected(self, session: Session) -> None:
        brief_id = new_brief(session)
        with pytest.raises(IntegrityError):
            complete_brief(
                session, brief_id, brief=gated_brief(), passed=True, verdicts=[],
                rulebook_version=1, pins=PINS, judged=judged([judge_row("M3", "C1", fact=None)]),
            )  # fmt: skip
        assert row(session, brief_id)[0] == "running"

    def test_an_unknown_outcome_is_rejected(self, session: Session) -> None:
        brief_id = new_brief(session)
        insert_bad = sa.text(
            "INSERT INTO verdicts (brief_id, criterion, source, claim_id, verdict, "
            "rulebook_version, judge_model, fact, outcome) VALUES (:id, 'M3', 'judge', 'C1', "
            "'pass', 1, 'm', '{}', 'maybe')"
        )
        with pytest.raises(IntegrityError):
            session.execute(insert_bad, {"id": brief_id})
        session.rollback()


def with_question(brief: Brief) -> Brief:
    """``brief`` as a brief that answers a question (schema v3 before the gate, v4 after)."""
    return brief.model_copy(
        update={
            "angle": None,
            "angle_question": "Why do we procrastinate?",
            "angle_source": "owner",
            "answer": Cited(text="An answer.", claim_ids=["C1"]),
        }
    )


class TestSchemaVersion:
    """``complete_brief`` stores the version that says whether the brief was gated and whether
    it answers a question: 1 and 2 as before, 3 and 4 with a question."""

    def stored_version(self, session: Session, brief: Brief | GatedBrief) -> int:
        brief_id = new_brief(session)
        complete_brief(
            session, brief_id, brief=brief, passed=True, verdicts=[],
            rulebook_version=1, pins=PINS,
        )  # fmt: skip
        record = get_brief(session, brief_id)
        assert record is not None
        return record.schema_version

    def test_an_ungated_brief_with_a_question_is_version_3(self, session: Session) -> None:
        assert self.stored_version(session, with_question(make_brief())) == 3

    def test_a_gated_brief_with_a_question_is_version_4(self, session: Session) -> None:
        gated = GatedBrief.model_validate(with_question(make_brief()).model_dump(mode="json"))
        assert self.stored_version(session, gated) == 4

    def test_briefs_without_a_question_keep_versions_1_and_2(self, session: Session) -> None:
        assert self.stored_version(session, make_brief()) == 1
        assert self.stored_version(session, gated_brief()) == 2

    def test_a_brief_with_a_question_reads_back_whole(self, session: Session) -> None:
        brief_id = new_brief(session)
        brief = with_question(make_brief())
        complete_brief(
            session, brief_id, brief=brief, passed=True, verdicts=[],
            rulebook_version=1, pins=PINS,
        )  # fmt: skip
        record = get_brief(session, brief_id)
        assert record is not None and record.brief is not None
        assert record.brief.model_dump() == brief.model_dump()


class TestGetBrief:
    def test_missing_returns_none(self, session: Session) -> None:
        assert get_brief(session, "b_missing") is None

    def test_running_brief_has_no_verdicts(self, session: Session) -> None:
        record = get_brief(session, new_brief(session, topic="abc"))
        assert isinstance(record, BriefRecord)
        assert (record.topic, record.status, record.verdicts) == ("abc", "running", [])


class TestListBriefs:
    def test_newest_first_and_default_origin(self, session: Session) -> None:
        first = new_brief(session, "one")
        second = new_brief(session, "two")
        new_brief(session, "exp", origin="experiment")

        page = list_briefs(session, status=None, passed=None, origin="api", limit=50, cursor=None)

        assert [item.id for item in page.items] == [second, first]
        assert page.next_cursor is None

    def test_origin_filter(self, session: Session) -> None:
        new_brief(session, "one")
        exp = new_brief(session, "exp", origin="experiment")

        page = list_briefs(
            session, status=None, passed=None, origin="experiment", limit=50, cursor=None
        )

        assert [item.id for item in page.items] == [exp]

    def test_status_and_passed_filters(self, session: Session) -> None:
        running = new_brief(session, "running")
        done = new_brief(session, "done")
        failed = new_brief(session, "failed")
        errored = new_brief(session, "errored")
        finish_brief(
            session, done, status="complete", passed=True, brief=make_brief(),
            error_detail=None, rulebook_version=1, pins=PINS,
        )  # fmt: skip
        finish_brief(
            session, failed, status="complete", passed=False, brief=make_brief(),
            error_detail=None, rulebook_version=1, pins=PINS,
        )  # fmt: skip
        finish_brief(
            session, errored, status="error", passed=None, brief=None,
            error_detail="x", rulebook_version=None, pins=PINS,
        )  # fmt: skip

        def ids(status: Status | None, passed: bool | None) -> list[str]:
            page = list_briefs(
                session, status=status, passed=passed, origin="api", limit=50, cursor=None
            )
            return [item.id for item in page.items]

        assert ids("running", None) == [running]
        assert ids("complete", None) == [failed, done]
        assert ids("complete", True) == [done]
        assert ids("complete", False) == [failed]
        assert ids("error", None) == [errored]
        assert ids(None, True) == [done]

    def test_summary_has_no_brief_or_verdicts(self, session: Session) -> None:
        new_brief(session)
        page = list_briefs(session, status=None, passed=None, origin="api", limit=50, cursor=None)
        assert "brief" not in type(page.items[0]).model_fields
        assert "verdicts" not in type(page.items[0]).model_fields

    def test_paginates_with_cursor(self, session: Session) -> None:
        created = [new_brief(session, f"t{n}") for n in range(5)]
        newest_first = list(reversed(created))

        page1 = list_briefs(session, status=None, passed=None, origin="api", limit=2, cursor=None)
        assert [i.id for i in page1.items] == newest_first[:2]
        assert page1.next_cursor is not None

        page2 = list_briefs(
            session, status=None, passed=None, origin="api", limit=2, cursor=page1.next_cursor
        )
        assert [i.id for i in page2.items] == newest_first[2:4]
        assert page2.next_cursor is not None

        page3 = list_briefs(
            session, status=None, passed=None, origin="api", limit=2, cursor=page2.next_cursor
        )
        assert [i.id for i in page3.items] == newest_first[4:]
        assert page3.next_cursor is None


class TestFactCount:
    def test_list_and_record_count_the_stored_facts(self, session: Session) -> None:
        done = new_brief(session, "done")
        complete_brief(
            session, done, brief=make_brief(), passed=True, verdicts=[], rulebook_version=2,
            pins=PINS,
        )  # fmt: skip
        running = new_brief(session, "running")

        counts = {item.id: item.fact_count for item in list_briefs(session).items}
        assert counts == {done: 8, running: None}
        record = get_brief(session, done)
        assert record is not None
        assert record.fact_count == 8

    def test_a_document_without_a_claims_list_counts_as_none(self, session: Session) -> None:
        done = new_brief(session)
        complete_brief(
            session, done, brief=make_brief(), passed=True, verdicts=[], rulebook_version=2,
            pins=PINS,
        )  # fmt: skip
        session.execute(
            sa.text("""UPDATE briefs SET brief = '{"claims": "x"}' WHERE id = :id"""),
            {"id": done},
        )
        session.commit()

        [item] = list_briefs(session).items
        assert item.fact_count is None


class TestSourcePages:
    def test_saved_pages_read_back_by_source_id(self, session: Session) -> None:
        brief_id = new_brief(session)
        pages = [
            SourcePage("S1", "https://e.com/a", "Page one text."),
            SourcePage("S2", "https://e.com/b", "Page two text."),
        ]
        save_source_pages(session, brief_id, pages)
        assert get_source_pages(session, brief_id) == {p.source_id: p for p in pages}

    def test_saving_again_replaces_the_earlier_pages(self, session: Session) -> None:
        brief_id = new_brief(session)
        save_source_pages(session, brief_id, [SourcePage("S1", "https://e.com/a", "old")])
        save_source_pages(session, brief_id, [SourcePage("S2", "https://e.com/b", "new")])
        assert list(get_source_pages(session, brief_id)) == ["S2"]

    def test_adding_pages_keeps_the_earlier_ones(self, session: Session) -> None:
        brief_id = new_brief(session)
        first_research = SourcePage("S1", "https://e.com/a", "round one")
        second_research = SourcePage("S2", "https://e.com/b", "round two")
        save_source_pages(session, brief_id, [first_research])
        add_source_pages(session, brief_id, [second_research])
        assert get_source_pages(session, brief_id) == {"S1": first_research, "S2": second_research}

    def test_adding_no_pages_changes_nothing(self, session: Session) -> None:
        brief_id = new_brief(session)
        first_research = SourcePage("S1", "https://e.com/a", "round one")
        save_source_pages(session, brief_id, [first_research])
        add_source_pages(session, brief_id, [])
        assert get_source_pages(session, brief_id) == {"S1": first_research}

    def test_no_pages_saved_reads_as_empty(self, session: Session) -> None:
        assert get_source_pages(session, new_brief(session)) == {}


def completed(
    session: Session,
    topic: str = "topic",
    *,
    origin: str = "api",
    passed: bool = True,
    gated: bool = False,
) -> str:
    """A complete brief: ungated (no ``judged_with``), unless ``gated``."""
    brief_id = new_brief(session, topic, origin)
    complete_brief(
        session, brief_id, brief=gated_brief() if gated else make_brief(), passed=passed,
        verdicts=[], rulebook_version=1, pins=PINS,
        judged=judged([judge_row("M3", "C1")]) if gated else None,
    )  # fmt: skip
    return brief_id


class TestUngatedBriefs:
    def test_lists_only_api_briefs_that_passed_without_being_judged_oldest_first(
        self, session: Session
    ) -> None:
        first = completed(session, "El nino")
        second = completed(session, "La nina")
        completed(session, "experiment", origin="experiment")
        completed(session, "failed", passed=False)
        completed(session, "gated", gated=True)
        new_brief(session, "still running")
        assert list_ungated_passed_briefs(session) == [
            UngatedBrief(first, "El nino"),
            UngatedBrief(second, "La nina"),
        ]

    def test_unpassing_sets_passed_false_with_a_status_changed_event(
        self, session: Session
    ) -> None:
        brief_id = completed(session, "El nino")
        before = updated_at(session, brief_id)
        changed = unpass_ungated_briefs(session, [brief_id], reason=PASSED_BEFORE_GATE)
        assert changed == [UngatedBrief(brief_id, "El nino")]
        record = get_brief(session, brief_id)
        assert record is not None
        assert (record.status, record.passed, record.judged_with) == ("complete", False, None)
        assert record.error_detail == "Retired: made before fact-checking existed"
        assert record.brief is not None  # still readable
        assert record.brief.model_dump() == make_brief().model_dump()
        assert updated_at(session, brief_id) > before
        assert event_details(session, brief_id)[-1] == (
            "status_changed",
            {
                "from": "complete",
                "to": "complete",
                "passed": "true→false",
                "reason": "passed before the gate existed",
            },
        )

    def test_unpassing_is_guarded_to_briefs_still_ungated_and_passed(
        self, session: Session
    ) -> None:
        experiment = completed(session, origin="experiment")
        failed = completed(session, passed=False)
        gated = completed(session, gated=True)
        running = new_brief(session)
        ids = [experiment, failed, gated, running, "b_unknown"]
        assert unpass_ungated_briefs(session, ids, reason=PASSED_BEFORE_GATE) == []
        for brief_id in (experiment, gated):
            assert row(session, brief_id)[:2] == ("complete", True)
        assert row(session, running)[:2] == ("running", None)
        assert [kind for kind, _ in event_details(session, failed)] == [
            "created",
            "status_changed",
        ]

    def test_unpassing_twice_changes_nothing_the_second_time(self, session: Session) -> None:
        brief_id = completed(session)
        unpass_ungated_briefs(session, [brief_id], reason=PASSED_BEFORE_GATE)
        assert unpass_ungated_briefs(session, [brief_id], reason=PASSED_BEFORE_GATE) == []
        assert len(event_details(session, brief_id)) == 3

    def test_unpassing_nothing_is_fine(self, session: Session) -> None:
        assert unpass_ungated_briefs(session, [], reason=PASSED_BEFORE_GATE) == []


def finished_at(session: Session, brief_id: str) -> datetime | None:
    value: datetime | None = session.execute(
        sa.text("SELECT finished_at FROM briefs WHERE id = :id"), {"id": brief_id}
    ).scalar_one()
    return value


def first_running_event_at(session: Session, brief_id: str) -> datetime:
    value: datetime = session.execute(
        sa.text(
            "SELECT min(created_at) FROM brief_events WHERE brief_id = :id "
            "AND kind = 'status_changed' AND detail->>'from' = 'running'"
        ),
        {"id": brief_id},
    ).scalar_one()
    return value


class TestFinishedAt:
    def test_a_running_brief_has_none(self, session: Session) -> None:
        brief_id = new_brief(session)
        set_current_step(session, brief_id, "planning")

        assert finished_at(session, brief_id) is None
        record = get_brief(session, brief_id)
        assert record is not None
        assert record.finished_at is None
        [item] = list_briefs(session).items
        assert item.finished_at is None

    @pytest.mark.parametrize("status", ["insufficient", "error"])
    def test_finish_sets_it_with_its_event(
        self, session: Session, status: Literal["insufficient", "error"]
    ) -> None:
        brief_id = new_brief(session)
        finish_brief(
            session, brief_id, status=status, passed=None, brief=None,
            error_detail="boom", rulebook_version=None, pins=PINS,
        )  # fmt: skip

        stamp = finished_at(session, brief_id)
        assert stamp is not None
        assert stamp == first_running_event_at(session, brief_id)  # same transaction
        record = get_brief(session, brief_id)
        assert record is not None
        assert record.finished_at == stamp
        [item] = list_briefs(session).items
        assert item.finished_at == stamp

    def test_complete_sets_it(self, session: Session) -> None:
        brief_id = new_brief(session)
        complete_brief(
            session, brief_id, brief=make_brief(), passed=True, verdicts=[],
            rulebook_version=2, pins=PINS,
        )  # fmt: skip

        stamp = finished_at(session, brief_id)
        assert stamp is not None
        assert stamp == first_running_event_at(session, brief_id)

    def test_the_startup_clean_up_sets_it(self, session: Session) -> None:
        brief_id = new_brief(session)
        experiment = new_brief(session, origin="experiment")

        interrupt_running_api_briefs(session, pins=PINS)

        stamp = finished_at(session, brief_id)
        assert stamp is not None
        assert stamp == first_running_event_at(session, brief_id)
        assert finished_at(session, experiment) is None

    def test_a_late_finish_does_not_move_it(self, session: Session) -> None:
        brief_id = new_brief(session)
        finish_brief(
            session, brief_id, status="error", passed=None, brief=None,
            error_detail="boom", rulebook_version=None, pins=PINS,
        )  # fmt: skip
        stamp = finished_at(session, brief_id)

        assert finish_brief(
            session, brief_id, status="error", passed=None, brief=None,
            error_detail="interrupted", rulebook_version=None, pins=PINS,
        ) is False  # fmt: skip
        assert interrupt_running_api_briefs(session, pins=PINS) == []

        assert finished_at(session, brief_id) == stamp

    def test_retiring_a_brief_does_not_change_it(self, session: Session) -> None:
        brief_id = completed(session)
        stamp = finished_at(session, brief_id)
        before = updated_at(session, brief_id)

        assert unpass_ungated_briefs(session, [brief_id], reason=PASSED_BEFORE_GATE)

        assert updated_at(session, brief_id) > before
        assert finished_at(session, brief_id) == stamp

    def test_a_running_brief_cannot_have_one(self, session: Session) -> None:
        brief_id = new_brief(session)
        with pytest.raises(IntegrityError):
            session.execute(
                sa.text("UPDATE briefs SET finished_at = now() WHERE id = :id"),
                {"id": brief_id},
            )
        session.rollback()
