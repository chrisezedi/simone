"""The stored login check: trade the saved long-lived login for an access token. The pretend
Google plays Google; a counting session factory shows no database session is held while waiting."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx2
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlmodel import Session

from agents.publisher.google_addresses import GoogleAddresses
from agents.publisher.google_login import YouTubeKeys
from agents.publisher.stored_login_check import (
    StoredLoginProblem,
    StoredLoginWorks,
    check_stored_login,
)
from core.db.connected_accounts_repo import (
    get_connected_account,
    save_connected_account,
)
from core.db.connection import SessionFactory
from tests.pretend_youtube.pretend_server import create_pretend_server
from tests.publisher.test_pretend_server import CLIENT_ID, FakeClock, log_in

SECRET = "secret"
ADDRESSES = GoogleAddresses(
    login_page="http://pretend.test/o/oauth2/v2/auth",
    token="http://pretend.test/token",
    youtube_api="http://pretend.test/youtube/v3",
    video_upload="http://pretend.test/upload/youtube/v3/videos",
)
NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
GOOD_KEYS = YouTubeKeys(client_id=CLIENT_ID, client_secret=SECRET)


class PretendGoogleTransport(httpx2.BaseTransport):
    """Carries the check's requests to the pretend Google in this process. Remembers how many
    requests it got, and runs ``while_waiting`` once the request is in Google's hands."""

    def __init__(self, pretend: TestClient) -> None:
        self._pretend = pretend
        self.requests_received = 0
        self.while_waiting: Callable[[], None] | None = None

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        self.requests_received += 1
        if self.while_waiting is not None:
            self.while_waiting()
        reply = self._pretend.request(
            request.method,
            str(request.url),
            content=request.read(),
            headers={"content-type": request.headers["content-type"]},
        )
        return httpx2.Response(
            reply.status_code,
            headers={"content-type": reply.headers["content-type"]},
            content=reply.content,
        )


class FixedReplyTransport(httpx2.BaseTransport):
    def __init__(self, reply: httpx2.Response | Exception) -> None:
        self._reply = reply

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        if isinstance(self._reply, Exception):
            raise self._reply
        return self._reply


class WatchedSession(Session):
    """A session that counts itself while it is open."""

    open_count = 0

    def __init__(self, engine: sa.Engine) -> None:
        super().__init__(engine)
        WatchedSession.open_count += 1

    def close(self) -> None:
        super().close()
        WatchedSession.open_count -= 1


@dataclass
class Setup:
    pretend: TestClient
    clock: FakeClock
    transport: PretendGoogleTransport
    factory: SessionFactory
    engine: sa.Engine

    def check(
        self,
        keys: YouTubeKeys = GOOD_KEYS,
        transport: httpx2.BaseTransport | None = None,
    ) -> StoredLoginWorks | StoredLoginProblem:
        return check_stored_login(
            keys,
            ADDRESSES,
            session_factory=self.factory,
            http_client=httpx2.Client(transport=transport or self.transport),
            now=lambda: NOW,
        )

    def save_login(
        self, refresh_token: str | None, login_expires_at: datetime | None = None
    ) -> None:
        with self.factory() as session:
            save_connected_account(
                session,
                platform="youtube",
                channel_id="UC-pretend-subspace",
                channel_title="subspace",
                channel_handle="@example_channel",
                refresh_token=refresh_token,
                login_expires_at=login_expires_at,
            )

    def saved_refresh_token(self) -> str | None:
        with self.factory() as session:
            account = get_connected_account(session, "youtube")
        assert account is not None
        return account.refresh_token

    def log_in_and_save(self, lifetime: str = "604800") -> str:
        reply = log_in(self.pretend, lifetime=lifetime)
        refresh_token = str(reply["refresh_token"])
        self.save_login(refresh_token)
        return refresh_token


@pytest.fixture
def setup(session: Session, migrated_engine: sa.Engine) -> Setup:
    """The ``session`` fixture empties the tables first; the test then uses its own sessions."""
    WatchedSession.open_count = 0
    clock = FakeClock()
    pretend = TestClient(create_pretend_server(clock), follow_redirects=False)
    return Setup(
        pretend,
        clock,
        PretendGoogleTransport(pretend),
        lambda: WatchedSession(migrated_engine),
        migrated_engine,
    )


def test_a_good_stored_login_gives_an_access_token(setup: Setup) -> None:
    refresh_token = setup.log_in_and_save()

    outcome = setup.check()

    assert isinstance(outcome, StoredLoginWorks)
    assert outcome.access_token.startswith("pretend-access-")
    assert setup.saved_refresh_token() == refresh_token


def test_the_access_token_never_shows_when_printed(setup: Setup) -> None:
    setup.log_in_and_save()

    outcome = setup.check()

    assert isinstance(outcome, StoredLoginWorks)
    assert outcome.access_token not in repr(outcome)
    assert outcome.access_token not in str(outcome)


def test_nothing_secret_is_logged(setup: Setup, caplog: pytest.LogCaptureFixture) -> None:
    refresh_token = setup.log_in_and_save()
    caplog.set_level(logging.DEBUG)

    setup.check()
    setup.check(YouTubeKeys(CLIENT_ID, "wrong-secret"))
    setup.check(YouTubeKeys("another-client", SECRET))

    for secret in (refresh_token, SECRET, "wrong-secret", "pretend-access-"):
        assert secret not in caplog.text


def test_no_database_session_is_open_while_waiting_for_google(setup: Setup) -> None:
    setup.log_in_and_save()
    connections_in_use: list[int] = []
    setup.transport.while_waiting = lambda: connections_in_use.append(WatchedSession.open_count)

    setup.check()

    assert connections_in_use == [0]


def test_nothing_connected_needs_a_login_and_google_is_not_asked(setup: Setup) -> None:
    assert setup.check() is StoredLoginProblem.LOGIN_NEEDED
    assert setup.transport.requests_received == 0


def test_an_emptied_stored_login_needs_a_login_and_google_is_not_asked(setup: Setup) -> None:
    setup.save_login(None)

    assert setup.check() is StoredLoginProblem.LOGIN_NEEDED
    assert setup.transport.requests_received == 0


def test_a_login_whose_time_has_passed_needs_a_login_without_asking_google(
    setup: Setup,
) -> None:
    refresh_token = setup.log_in_and_save()
    setup.save_login(refresh_token, login_expires_at=NOW - timedelta(seconds=1))

    assert setup.check() is StoredLoginProblem.LOGIN_NEEDED

    assert setup.transport.requests_received == 0
    assert setup.saved_refresh_token() == refresh_token  # Google did not say so: kept


def test_a_login_with_time_left_is_asked_about(setup: Setup) -> None:
    refresh_token = setup.log_in_and_save()
    setup.save_login(refresh_token, login_expires_at=NOW + timedelta(days=1))

    assert isinstance(setup.check(), StoredLoginWorks)


def test_a_login_google_has_let_run_out_needs_a_login_and_the_stored_token_is_emptied(
    setup: Setup,
) -> None:
    setup.log_in_and_save(lifetime="10")
    setup.clock.now += 11

    assert setup.check() is StoredLoginProblem.LOGIN_NEEDED

    assert setup.saved_refresh_token() is None


def test_a_login_google_does_not_know_needs_a_login_and_is_emptied(setup: Setup) -> None:
    setup.save_login("never-issued-by-google")

    assert setup.check() is StoredLoginProblem.LOGIN_NEEDED

    assert setup.saved_refresh_token() is None


def test_a_login_made_for_another_client_needs_a_login_and_is_emptied(setup: Setup) -> None:
    setup.log_in_and_save()

    outcome = setup.check(YouTubeKeys("another-client", SECRET))

    assert outcome is StoredLoginProblem.LOGIN_NEEDED
    assert setup.saved_refresh_token() is None


def test_a_newer_login_saved_while_waiting_is_not_emptied(setup: Setup) -> None:
    setup.save_login("never-issued-by-google")

    def owner_logs_in_again_meanwhile() -> None:
        setup.save_login("a-newer-login")

    setup.transport.while_waiting = owner_logs_in_again_meanwhile

    assert setup.check() is StoredLoginProblem.LOGIN_NEEDED

    assert setup.saved_refresh_token() == "a-newer-login"


def test_a_login_disconnected_while_waiting_does_not_fail_the_check(setup: Setup) -> None:
    setup.save_login("never-issued-by-google")

    def owner_disconnects_meanwhile() -> None:
        with setup.factory() as session:
            session.execute(sa.text("DELETE FROM connected_accounts"))
            session.commit()

    setup.transport.while_waiting = owner_disconnects_meanwhile

    assert setup.check() is StoredLoginProblem.LOGIN_NEEDED


def test_keys_google_refuses_are_named_and_the_stored_login_is_kept(setup: Setup) -> None:
    refresh_token = setup.log_in_and_save()

    outcome = setup.check(YouTubeKeys(CLIENT_ID, "wrong-secret"))

    assert outcome is StoredLoginProblem.KEYS_REFUSED
    assert setup.saved_refresh_token() == refresh_token


@pytest.mark.parametrize(
    "reply",
    [
        httpx2.ConnectError("no connection"),
        httpx2.ReadTimeout("too slow"),
        RuntimeError("something nobody expected"),
        httpx2.Response(500, json={"error": "backend_error"}),
        httpx2.Response(503, text="down"),
        httpx2.Response(400, json={"error": "something_new"}),
        httpx2.Response(400, text="not json"),
        httpx2.Response(302, headers={"location": "http://elsewhere.test/"}),
        httpx2.Response(200, text="not json"),
        httpx2.Response(200, json={"token_type": "Bearer"}),
        httpx2.Response(200, json={"access_token": ""}),
    ],
)
def test_anything_unexpected_counts_as_google_unreachable_and_keeps_the_stored_login(
    setup: Setup, reply: httpx2.Response | Exception
) -> None:
    refresh_token = setup.log_in_and_save()

    outcome = setup.check(transport=FixedReplyTransport(reply))

    assert outcome is StoredLoginProblem.GOOGLE_UNREACHABLE
    assert setup.saved_refresh_token() == refresh_token
