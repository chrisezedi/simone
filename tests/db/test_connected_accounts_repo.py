"""Tests for the connected accounts repository (one saved login per platform) against the real
test database."""

from datetime import UTC, datetime

from sqlmodel import Session

from core.db.connected_accounts_repo import (
    ConnectedAccount,
    forget_connected_account,
    get_connected_account,
    save_connected_account,
)

LOGIN_RUNS_OUT = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)


def save_first_channel(session: Session) -> None:
    save_connected_account(
        session,
        platform="youtube",
        channel_id="UC-first",
        channel_title="First channel",
        channel_handle="@first",
        refresh_token="refresh-first",
        login_expires_at=LOGIN_RUNS_OUT,
    )


def test_nothing_is_connected_at_first(session: Session) -> None:
    assert get_connected_account(session, "youtube") is None


def test_a_saved_account_is_read_back_with_both_times_set(session: Session) -> None:
    save_first_channel(session)

    account = get_connected_account(session, "youtube")

    assert account is not None
    assert account.platform == "youtube"
    assert account.channel_id == "UC-first"
    assert account.channel_title == "First channel"
    assert account.channel_handle == "@first"
    assert account.refresh_token == "refresh-first"
    assert account.login_expires_at == LOGIN_RUNS_OUT
    assert account.connected_at <= account.updated_at


def test_the_optional_parts_may_be_empty(session: Session) -> None:
    save_connected_account(
        session,
        platform="youtube",
        channel_id="UC-bare",
        channel_title="No handle",
        channel_handle=None,
        refresh_token=None,
        login_expires_at=None,
    )

    account = get_connected_account(session, "youtube")

    assert account is not None
    assert account.channel_handle is None
    assert account.refresh_token is None
    assert account.login_expires_at is None


def test_saving_again_replaces_the_whole_login_and_moves_the_times(session: Session) -> None:
    save_first_channel(session)
    first = get_connected_account(session, "youtube")
    assert first is not None

    save_connected_account(
        session,
        platform="youtube",
        channel_id="UC-second",
        channel_title="Second channel",
        channel_handle=None,
        refresh_token="refresh-second",
        login_expires_at=None,
    )

    second = get_connected_account(session, "youtube")
    assert second is not None
    assert second.channel_id == "UC-second"
    assert second.channel_title == "Second channel"
    assert second.channel_handle is None
    assert second.refresh_token == "refresh-second"
    assert second.login_expires_at is None
    assert second.connected_at >= first.connected_at
    assert second.updated_at >= first.updated_at


def test_forgetting_removes_the_account(session: Session) -> None:
    save_first_channel(session)

    forget_connected_account(session, "youtube")

    assert get_connected_account(session, "youtube") is None


def test_forgetting_when_nothing_is_connected_is_not_an_error(session: Session) -> None:
    forget_connected_account(session, "youtube")

    assert get_connected_account(session, "youtube") is None


def test_the_refresh_token_never_shows_when_the_account_is_printed(session: Session) -> None:
    save_first_channel(session)
    account = get_connected_account(session, "youtube")
    assert isinstance(account, ConnectedAccount)

    assert "refresh-first" not in repr(account)
