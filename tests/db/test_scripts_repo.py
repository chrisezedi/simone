"""Tests for the scripts repository (one script per board brief) against the real test database."""

from decimal import Decimal

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from agents.scriptwriter.script_prompt import SCRIPT_RULES_PROMPT_NAME
from core.db.briefs_repo import (
    Origin,
    complete_brief,
    create_running_brief,
    finish_brief,
    get_brief,
    get_stored_brief_document,
    list_briefs,
)
from core.db.scripts_repo import (
    SCRIPT_INTERRUPTED_REASON,
    fail_script,
    finish_script,
    get_script_for_brief,
    has_writing_script,
    interrupt_writing_scripts,
    record_script_prompt_and_model,
    start_script_on_request,
)
from tests.db.test_briefs_repo import PINS, make_brief

SCRIPT_JSON: dict[str, object] = {"frames": [{"title": "Hook", "voiceover": "Hi", "scene": "A"}]}


def make_finished_brief(
    session: Session, *, origin: Origin = "api", passed: bool = True, topic: str = "why cats"
) -> str:
    brief_id = create_running_brief(session, topic=topic, origin=origin, forced=False)
    complete_brief(
        session,
        brief_id,
        brief=make_brief(),
        passed=passed,
        verdicts=[],
        rulebook_version=1,
        pins=PINS,
    )
    return brief_id


def script_rows(session: Session) -> list[tuple[str, str]]:
    rows = session.execute(sa.text("SELECT brief_id, status FROM scripts ORDER BY id")).all()
    return [(str(r[0]), str(r[1])) for r in rows]


def write_ready_script(session: Session, brief_id: str) -> None:
    record_script_prompt_and_model(
        session, brief_id, prompt_name="scriptwriter/why_story", prompt_version=7, model="openai/m"
    )
    assert finish_script(
        session,
        brief_id,
        script=SCRIPT_JSON,
        storyboard_markdown="# Storyboard",
        cost_usd=0.031,
        duration_seconds=12.5,
        langfuse_trace_id="trace-1",
    )


class TestScriptRowAddedWhenTheBriefIsSaved:
    def test_a_passed_board_brief_gets_a_writing_script_in_the_same_save(
        self, session: Session
    ) -> None:
        brief_id = make_finished_brief(session)

        script = get_script_for_brief(session, brief_id)
        assert script is not None
        assert script.status == "writing"
        assert script.prompt_name == SCRIPT_RULES_PROMPT_NAME
        assert script.finished_at is None

    def test_an_experiment_brief_gets_no_script(self, session: Session) -> None:
        make_finished_brief(session, origin="experiment")
        assert script_rows(session) == []

    def test_a_brief_that_did_not_pass_gets_no_script(self, session: Session) -> None:
        make_finished_brief(session, passed=False)
        assert script_rows(session) == []

    def test_an_errored_brief_gets_no_script(self, session: Session) -> None:
        brief_id = create_running_brief(session, topic="t", origin="api", forced=False)
        finish_brief(
            session,
            brief_id,
            status="error",
            passed=None,
            brief=None,
            error_detail="x",
            rulebook_version=None,
            pins=PINS,
        )
        assert script_rows(session) == []

    def test_a_failed_script_insert_rolls_the_brief_save_back(self, session: Session) -> None:
        brief_id = create_running_brief(session, topic="t", origin="api", forced=False)
        # A script row that already exists makes the save's insert clash.
        session.execute(
            sa.text(
                "INSERT INTO scripts (brief_id, status, prompt_name) VALUES (:id, 'writing', 'p')"
            ),
            {"id": brief_id},
        )
        session.commit()

        with pytest.raises(IntegrityError):
            complete_brief(
                session,
                brief_id,
                brief=make_brief(),
                passed=True,
                verdicts=[],
                rulebook_version=1,
                pins=PINS,
            )

        record = get_brief(session, brief_id)
        assert record is not None
        assert record.status == "running"


class TestChecks:
    def _insert(self, session: Session, brief_id: str, values: str) -> None:
        session.execute(
            sa.text(
                "INSERT INTO scripts (brief_id, prompt_name, status, script, storyboard_markdown, "
                f"failure_reason, finished_at, prompt_version, model) VALUES (:id, 'p', {values})"
            ),
            {"id": brief_id},
        )

    @pytest.mark.parametrize(
        "values",
        [
            "'ready', NULL, 'md', NULL, now(), 1, 'm'",  # ready without the script
            "'ready', '{}', NULL, NULL, now(), 1, 'm'",  # ready without the storyboard
            "'writing', '{}', 'md', NULL, NULL, 1, 'm'",  # a script while still writing
            "'failed', NULL, NULL, NULL, now(), NULL, NULL",  # failed with no reason
            "'writing', NULL, NULL, 'why', NULL, NULL, NULL",  # a reason while writing
            "'writing', NULL, NULL, NULL, now(), NULL, NULL",  # finished while writing
            "'failed', NULL, NULL, 'why', NULL, NULL, NULL",  # failed with no finish time
            "'ready', '{}', 'md', NULL, now(), NULL, 'm'",  # ready with no prompt version
            "'ready', '{}', 'md', NULL, now(), 1, NULL",  # ready with no model
        ],
    )
    def test_refuses_an_inconsistent_row(self, session: Session, values: str) -> None:
        brief_id = make_finished_brief(session, passed=False)
        with pytest.raises(IntegrityError):
            self._insert(session, brief_id, values)
        session.rollback()

    def test_one_script_per_brief(self, session: Session) -> None:
        brief_id = make_finished_brief(session)  # already has its writing row
        with pytest.raises(IntegrityError):
            self._insert(session, brief_id, "'writing', NULL, NULL, NULL, NULL, NULL, NULL")
        session.rollback()

    def test_deleting_the_brief_deletes_its_script(self, session: Session) -> None:
        brief_id = make_finished_brief(session)
        session.execute(sa.text("DELETE FROM briefs WHERE id = :id"), {"id": brief_id})
        session.commit()
        assert script_rows(session) == []


class TestGuardedWrites:
    def test_finish_saves_the_script(self, session: Session) -> None:
        brief_id = make_finished_brief(session)
        write_ready_script(session, brief_id)

        script = get_script_for_brief(session, brief_id)
        assert script is not None
        assert script.status == "ready"
        assert script.script == SCRIPT_JSON
        assert script.storyboard_markdown == "# Storyboard"
        assert script.prompt_version == 7
        assert script.model == "openai/m"
        assert script.cost_usd == Decimal("0.031")
        assert script.duration_seconds == 12.5
        assert script.langfuse_trace_id == "trace-1"
        assert script.finished_at is not None
        assert script.failure_reason is None

    def test_fail_records_the_plain_reason(self, session: Session) -> None:
        brief_id = make_finished_brief(session)
        assert fail_script(session, brief_id, reason="The model didn't answer")

        script = get_script_for_brief(session, brief_id)
        assert script is not None
        assert script.status == "failed"
        assert script.failure_reason == "The model didn't answer"
        assert script.finished_at is not None

    def test_writes_after_the_script_finished_change_nothing(self, session: Session) -> None:
        brief_id = make_finished_brief(session)
        assert fail_script(session, brief_id, reason=SCRIPT_INTERRUPTED_REASON)

        assert not record_script_prompt_and_model(
            session, brief_id, prompt_name="scriptwriter/why_story", prompt_version=1, model="m"
        )
        assert not finish_script(
            session,
            brief_id,
            script=SCRIPT_JSON,
            storyboard_markdown="md",
            cost_usd=None,
            duration_seconds=None,
            langfuse_trace_id=None,
        )
        assert not fail_script(session, brief_id, reason="late")

        script = get_script_for_brief(session, brief_id)
        assert script is not None
        assert (script.status, script.failure_reason) == ("failed", SCRIPT_INTERRUPTED_REASON)

    def test_writes_for_a_brief_with_no_script_change_nothing(self, session: Session) -> None:
        brief_id = make_finished_brief(session, passed=False)
        assert not fail_script(session, brief_id, reason="x")
        assert get_script_for_brief(session, brief_id) is None


class TestInterruptSweep:
    def test_marks_every_writing_script_failed_and_leaves_the_rest(self, session: Session) -> None:
        writing = make_finished_brief(session, topic="a")
        ready = make_finished_brief(session, topic="b")
        write_ready_script(session, ready)
        failed = make_finished_brief(session, topic="c")
        fail_script(session, failed, reason="earlier")

        assert interrupt_writing_scripts(session) == [writing]

        statuses = {
            brief_id: get_script_for_brief(session, brief_id)
            for brief_id in (writing, ready, failed)
        }
        assert {k: (v.status if v else None) for k, v in statuses.items()} == {
            writing: "failed",
            ready: "ready",
            failed: "failed",
        }
        interrupted = statuses[writing]
        assert interrupted is not None
        assert interrupted.failure_reason == SCRIPT_INTERRUPTED_REASON


class TestStartOnRequest:
    def test_unknown_brief(self, session: Session) -> None:
        assert start_script_on_request(session, "b_missing") == "no_such_brief"

    def test_experiment_brief(self, session: Session) -> None:
        brief_id = make_finished_brief(session, origin="experiment")
        assert start_script_on_request(session, brief_id) == "experiment_brief"

    def test_running_brief(self, session: Session) -> None:
        brief_id = create_running_brief(session, topic="t", origin="api", forced=False)
        assert start_script_on_request(session, brief_id) == "brief_not_finished"

    def test_brief_that_did_not_pass(self, session: Session) -> None:
        brief_id = make_finished_brief(session, passed=False)
        assert start_script_on_request(session, brief_id) == "brief_not_passed"

    def test_script_already_writing(self, session: Session) -> None:
        brief_id = make_finished_brief(session)
        assert start_script_on_request(session, brief_id) == "already_writing"

    def test_script_already_written(self, session: Session) -> None:
        brief_id = make_finished_brief(session)
        write_ready_script(session, brief_id)
        assert start_script_on_request(session, brief_id) == "already_written"

    def test_an_older_passed_brief_with_no_script_starts_one(self, session: Session) -> None:
        brief_id = make_finished_brief(session)
        session.execute(sa.text("DELETE FROM scripts"))  # as before scripts existed
        session.commit()

        assert start_script_on_request(session, brief_id) == "started"

        script = get_script_for_brief(session, brief_id)
        assert script is not None
        assert script.status == "writing"

    def test_a_failed_script_starts_again_with_its_old_results_cleared(
        self, session: Session
    ) -> None:
        brief_id = make_finished_brief(session)
        record_script_prompt_and_model(
            session, brief_id, prompt_name="scriptwriter/why_story", prompt_version=3, model="m"
        )
        fail_script(
            session,
            brief_id,
            reason="boom",
            cost_usd=0.01,
            duration_seconds=3.0,
            langfuse_trace_id="t-old",
        )

        assert start_script_on_request(session, brief_id) == "started"

        script = get_script_for_brief(session, brief_id)
        assert script is not None
        assert script.status == "writing"
        assert script.failure_reason is None
        assert script.finished_at is None
        assert script.prompt_version is None
        assert script.cost_usd is None
        assert script.langfuse_trace_id is None
        assert script_rows(session) == [(brief_id, "writing")]

    def test_has_writing_script(self, session: Session) -> None:
        writing = make_finished_brief(session)
        not_passed = make_finished_brief(session, passed=False)
        assert has_writing_script(session, writing)
        assert not has_writing_script(session, not_passed)


class TestBriefReadsCarryTheScript:
    def test_list_and_get_carry_the_script_status_and_reason(self, session: Session) -> None:
        brief_id = make_finished_brief(session)
        fail_script(session, brief_id, reason="The model didn't answer")
        no_script = make_finished_brief(session, passed=False)

        listed = {item.id: item for item in list_briefs(session).items}
        assert listed[brief_id].script_status == "failed"
        assert listed[brief_id].script_failure_reason == "The model didn't answer"
        assert listed[no_script].script_status is None

        record = get_brief(session, brief_id)
        assert record is not None
        assert record.script_status == "failed"
        assert record.script_failure_reason == "The model didn't answer"

    def test_active_lists_running_briefs_and_briefs_whose_script_is_writing(
        self, session: Session
    ) -> None:
        running = create_running_brief(session, topic="r", origin="api", forced=False)
        writing = make_finished_brief(session, topic="w")
        ready = make_finished_brief(session, topic="s")
        write_ready_script(session, ready)
        make_finished_brief(session, passed=False, topic="f")
        create_running_brief(session, topic="x", origin="experiment", forced=False)

        active = list_briefs(session, active=True).items

        assert [item.id for item in active] == [writing, running]

    def test_stored_brief_document_is_the_json_as_saved(self, session: Session) -> None:
        brief_id = make_finished_brief(session)

        stored = get_stored_brief_document(session, brief_id)

        assert stored is not None
        assert stored.topic == "why cats"
        assert stored.brief_json == make_brief().model_dump(mode="json")
        assert get_stored_brief_document(session, "b_missing") is None
