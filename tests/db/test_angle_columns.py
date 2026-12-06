"""The question a brief answers, saved on the ``briefs`` row as soon as it is known (migration
0009): the columns, their CHECKs and the ``set_angle`` writer, on the real test database."""

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from simone.db.briefs_repo import (
    finish_brief,
    get_brief,
    list_briefs,
    set_angle,
    set_second_angle,
)
from tests.db.test_briefs_repo import PINS, new_brief, updated_at

QUESTION = "Why do cats purr?"


def stored_angle(session: Session, brief_id: str) -> tuple[object, ...]:
    row = session.execute(
        sa.text(
            "SELECT angle_question, angle_source, angle_attempt, first_angle_question, "
            "first_angle_failure FROM briefs WHERE id = :id"
        ),
        {"id": brief_id},
    ).one()
    return tuple(row)


def test_a_new_brief_has_no_question_yet(session: Session) -> None:
    brief_id = new_brief(session)
    assert stored_angle(session, brief_id) == (None, None, None, None, None)


def test_set_angle_saves_the_question_its_source_and_attempt_on_a_running_brief(
    session: Session,
) -> None:
    brief_id = new_brief(session)
    before = updated_at(session, brief_id)

    assert set_angle(session, brief_id, QUESTION, "owner", 1) is True

    assert stored_angle(session, brief_id) == (QUESTION, "owner", 1, None, None)
    assert updated_at(session, brief_id) > before


def test_the_question_shows_on_the_record_and_the_list(session: Session) -> None:
    brief_id = new_brief(session)
    set_angle(session, brief_id, QUESTION, "simone", 1)

    record = get_brief(session, brief_id)
    assert record is not None
    assert (record.angle_question, record.angle_source, record.angle_attempt) == (
        QUESTION,
        "simone",
        1,
    )
    [item] = list_briefs(session).items
    assert (item.angle_question, item.angle_source, item.angle_attempt) == (QUESTION, "simone", 1)
    assert (item.first_angle_question, item.first_angle_failure) == (None, None)


def test_set_angle_writes_nothing_once_the_brief_has_finished(session: Session) -> None:
    brief_id = new_brief(session)
    finish_brief(
        session, brief_id, status="error", passed=None, brief=None,
        error_detail="boom", rulebook_version=None, pins=PINS,
    )  # fmt: skip

    assert set_angle(session, brief_id, QUESTION, "owner", 1) is False

    assert stored_angle(session, brief_id) == (None, None, None, None, None)


def test_set_angle_on_an_unknown_brief_returns_false(session: Session) -> None:
    assert set_angle(session, "b_missing", QUESTION, "owner", 1) is False


def test_finishing_a_brief_keeps_its_question_for_the_failed_card(session: Session) -> None:
    brief_id = new_brief(session)
    set_angle(session, brief_id, QUESTION, "simone", 1)
    finish_brief(
        session, brief_id, status="insufficient", passed=None, brief=None,
        error_detail="no usable sources", rulebook_version=None, pins=PINS,
    )  # fmt: skip

    assert stored_angle(session, brief_id)[:3] == (QUESTION, "simone", 1)


@pytest.mark.parametrize(
    ("column", "value"),
    [("angle_source", "someone"), ("angle_attempt", 3), ("angle_attempt", 0)],
)
def test_the_checks_refuse_an_unknown_source_or_attempt(
    session: Session, column: str, value: object
) -> None:
    brief_id = new_brief(session)
    with pytest.raises(IntegrityError):
        session.execute(
            sa.text(f"UPDATE briefs SET {column} = :value WHERE id = :id"),
            {"value": value, "id": brief_id},
        )
    session.rollback()


def test_a_second_attempt_and_the_first_angles_failure_can_be_stored(session: Session) -> None:
    """Feature 2 writes these; the columns already exist so there is one migration."""
    brief_id = new_brief(session)
    session.execute(
        sa.text(
            "UPDATE briefs SET angle_question = 'Q2', angle_source = 'simone', angle_attempt = 2, "
            "first_angle_question = 'Q1', first_angle_failure = 'Not enough facts found' "
            "WHERE id = :id"
        ),
        {"id": brief_id},
    )
    session.commit()
    assert stored_angle(session, brief_id) == ("Q2", "simone", 2, "Q1", "Not enough facts found")


# --- Simone's second angle (feature 2) ---------------------------------------------------------

SECOND = "Why is the election being held now?"
FAILURE = "Not enough facts found"


def test_set_second_angle_saves_the_new_question_and_the_first_one_on_a_running_brief(
    session: Session,
) -> None:
    brief_id = new_brief(session)
    set_angle(session, brief_id, QUESTION, "simone", 1)
    before = updated_at(session, brief_id)

    assert set_second_angle(session, brief_id, SECOND, QUESTION, FAILURE) is True

    assert stored_angle(session, brief_id) == (SECOND, "simone", 2, QUESTION, FAILURE)
    assert updated_at(session, brief_id) > before
    [item] = list_briefs(session).items
    assert (item.angle_attempt, item.first_angle_question, item.first_angle_failure) == (
        2, QUESTION, FAILURE,
    )  # fmt: skip


def test_set_second_angle_writes_nothing_once_the_brief_has_finished(session: Session) -> None:
    brief_id = new_brief(session)
    set_angle(session, brief_id, QUESTION, "simone", 1)
    finish_brief(
        session, brief_id, status="insufficient", passed=None, brief=None,
        error_detail="no usable sources", rulebook_version=None, pins=PINS,
    )  # fmt: skip

    assert set_second_angle(session, brief_id, SECOND, QUESTION, FAILURE) is False

    assert stored_angle(session, brief_id) == (QUESTION, "simone", 1, None, None)


def test_set_second_angle_on_an_unknown_brief_returns_false(session: Session) -> None:
    assert set_second_angle(session, "b_missing", SECOND, QUESTION, FAILURE) is False


def test_the_checks_still_hold_after_a_second_angle(session: Session) -> None:
    brief_id = new_brief(session)
    set_second_angle(session, brief_id, SECOND, QUESTION, FAILURE)
    with pytest.raises(IntegrityError):
        session.execute(
            sa.text("UPDATE briefs SET angle_attempt = 3 WHERE id = :id"), {"id": brief_id}
        )
    session.rollback()
    assert stored_angle(session, brief_id) == (SECOND, "simone", 2, QUESTION, FAILURE)
