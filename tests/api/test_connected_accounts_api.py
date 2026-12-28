"""The Connected accounts routes, on the real test database. Whole logins run for real: Simone's
Google client is wired in-process to the pretend Google, and the test plays the browser (it
opens the pretend login page's form and returns to Simone's callback by hand)."""

import logging
import re
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import httpx2
import psycopg
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlmodel import Session

from agents.publisher.login_attempts import LoginAttempts
from core.api.app import BoardPostDraftWriter, create_app
from core.api.board_only_requests import FOREIGN_ORIGIN_REFUSED
from core.api.connected_accounts_routes import (
    BOARD_ADDRESS_NEEDED,
    BOARD_ADDRESS_NOT_ALLOWED,
    LOGIN_DID_NOT_FINISH_PAGE_SENTENCE,
    ConnectedAccountsDependencies,
)
from core.api.secret_free_logs import install_secret_free_logs
from core.config import Settings, load_settings
from core.db.connected_accounts_repo import get_connected_account, save_connected_account
from core.db.connection import session_factory
from tests.api.test_briefs_api import THIS_COMPUTER, noop_runner, noop_script_writer
from tests.pretend_instagram.in_process_transport import PretendInstagramTransport
from tests.pretend_instagram.pretend_server import (
    PRETEND_USERNAME,
    REFUSED_TOKEN,
    create_pretend_instagram,
)
from tests.pretend_youtube.pretend_server import create_pretend_server

BOARD = "http://localhost:5173"
PRETEND_ADDRESS = "http://127.0.0.1:8002"
PRETEND_INSTAGRAM_ADDRESS = "http://127.0.0.1:8003"
INSTAGRAM_TOKEN = "instagram-token-XYZ"
SIMONE_PORT = "8001"
CALLBACK_PATH = "/connected-accounts/youtube/callback"
RETURN_ADDRESS = f"http://localhost:{SIMONE_PORT}{CALLBACK_PATH}"
CLIENT_SECRET = "client-secret-XYZ"
UPLOAD = "https://www.googleapis.com/auth/youtube.upload"
READONLY = "https://www.googleapis.com/auth/youtube.readonly"
START_OF_TEST = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
ONE_DAY_LOGIN = "86400"
SEVEN_DAY_LOGIN = "604800"
EMPTY_ACCOUNT: dict[str, object] = {
    "state": "not_connected",
    "missing_settings": [],
    "channel_title": None,
    "channel_handle": None,
    "login_expires_at": None,
    "reconnect_soon": False,
    "other_channel": None,
}


def result_address(result: str) -> str:
    return f"{BOARD}/?page=connected-accounts&login={result}"


class MovableNow:
    """The clock Simone reads, which a test can move forward."""

    def __init__(self) -> None:
        self.value = START_OF_TEST

    def __call__(self) -> datetime:
        return self.value

    def move_forward(self, by: timedelta) -> None:
        self.value += by


class MovableAttemptClock:
    """The clock the login attempts use, in seconds."""

    def __init__(self) -> None:
        self.seconds = 1000.0

    def __call__(self) -> float:
        return self.seconds


class PretendGoogleTransport(httpx2.BaseTransport):
    """Carries Simone's requests to the pretend Google app in this process, and remembers what
    it was sent and what it answered. ``after_reply`` lets a test act while a login is half done."""

    def __init__(self, pretend: TestClient) -> None:
        self._pretend = pretend
        self.sent_addresses: list[str] = []
        self.reply_texts: list[str] = []
        self.after_reply: Callable[[], None] | None = None

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        self.sent_addresses.append(str(request.url))
        forwarded_headers = {
            name: value
            for name, value in request.headers.items()
            if name.lower()
            in (
                "content-type",
                "authorization",
                "x-upload-content-length",
                "x-upload-content-type",
            )
        }
        reply = self._pretend.request(
            request.method, str(request.url), content=request.read(), headers=forwarded_headers
        )
        self.reply_texts.append(reply.text)
        if self.after_reply is not None:
            self.after_reply()
        return httpx2.Response(
            reply.status_code,
            headers={
                name: reply.headers[name]
                for name in ("content-type", "location")
                if name in reply.headers
            },
            content=reply.content,
        )


class RefusingTransport(httpx2.BaseTransport):
    """Google is down: every request fails to connect."""

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("no connection")


class BrokenTransport(httpx2.BaseTransport):
    """Something unexpected goes wrong inside the request."""

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        raise RuntimeError("something unexpected")


class GoogleRefusesTransport(httpx2.BaseTransport):
    """Google answers every request with an error that is not about the keys."""

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(400, json={"error": "invalid_grant"})


class WatchedInstagramTransport(PretendInstagramTransport):
    """Carries Simone's requests to the pretend Instagram, remembers their paths, and lets a test
    make any of them fail."""

    def __init__(self, pretend: TestClient) -> None:
        super().__init__(pretend)
        self.paths: list[str] = []
        self.before_request: Callable[[str], None] = lambda path: None

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        self.paths.append(request.url.path)
        self.before_request(request.url.path)
        return super().handle_request(request)


@dataclass
class Harness:
    simone: TestClient
    pretend: TestClient
    transport: PretendGoogleTransport
    attempts: LoginAttempts
    attempt_clock: MovableAttemptClock
    now: MovableNow
    session: Session
    pretend_instagram: TestClient
    instagram: WatchedInstagramTransport
    waits: list[float]  # every wait Simone asked for; none really happens


class HarnessBuilder:
    """Starts Simone's app wired to a pretend Google; everything stops when the test ends."""

    def __init__(
        self, engine: sa.Engine, test_database_url: str, session: Session, stack: ExitStack
    ) -> None:
        self._engine = engine
        self._test_database_url = test_database_url
        self._session = session
        self._stack = stack

    def settings(self, changes: Mapping[str, str]) -> Settings:
        environment = {
            "OPENROUTER_API_KEY": "k",
            "EXA_API_KEY": "k",
            "LANGFUSE_PUBLIC_KEY": "k",
            "LANGFUSE_SECRET_KEY": "k",
            "LANGFUSE_BASE_URL": "https://example.test",
            "DATABASE_URL": self._test_database_url,
            "SIMONE_PORT": SIMONE_PORT,
            "SIMONE_CORS_ORIGINS": BOARD,
            "YOUTUBE_CLIENT_ID": "client-id-1",
            "YOUTUBE_CLIENT_SECRET": CLIENT_SECRET,
            "SIMONE_PRETEND_YOUTUBE_URL": PRETEND_ADDRESS,
            "INSTAGRAM_ACCESS_TOKEN": INSTAGRAM_TOKEN,
            "SIMONE_PRETEND_INSTAGRAM_URL": PRETEND_INSTAGRAM_ADDRESS,
        }
        environment.update(changes)
        return load_settings(environment)

    def start(
        self,
        settings_changes: Mapping[str, str] | None = None,
        other_transport: httpx2.BaseTransport | None = None,
        post_draft_writer: BoardPostDraftWriter | None = None,
    ) -> Harness:
        pretend = TestClient(create_pretend_server())
        transport = PretendGoogleTransport(pretend)
        attempt_clock = MovableAttemptClock()
        attempts = LoginAttempts(clock=attempt_clock)
        now = MovableNow()
        pretend_instagram = TestClient(create_pretend_instagram())
        instagram = WatchedInstagramTransport(pretend_instagram)
        waits: list[float] = []
        app = create_app(
            settings=self.settings(settings_changes or {}),
            session_factory=session_factory(self._engine),
            runner=noop_runner,
            script_writer=noop_script_writer,
            post_draft_writer=post_draft_writer,
            connected_accounts=ConnectedAccountsDependencies(
                google_http_client=httpx2.Client(transport=other_transport or transport),
                now=now,
                login_attempts=attempts,
                instagram_http_client=httpx2.Client(transport=instagram),
                sleep=waits.append,
            ),
        )
        simone = self._stack.enter_context(TestClient(app, base_url=THIS_COMPUTER))
        return Harness(
            simone,
            pretend,
            transport,
            attempts,
            attempt_clock,
            now,
            self._session,
            pretend_instagram,
            instagram,
            waits,
        )


# --- playing the owner and the browser ---------------------------------------------------------


@dataclass(frozen=True)
class GoogleChoices:
    """What the owner picks on the pretend Google's page."""

    account: str = "sample"
    lifetime: str = SEVEN_DAY_LOGIN
    long_lived: str = "yes"
    permissions: tuple[str, ...] = (UPLOAD, READONLY)
    decision: str = "allow"


@dataclass(frozen=True)
class CallbackReply:
    status_code: int
    location: str
    body: str


def start_login(h: Harness) -> str:
    reply = h.simone.post("/connected-accounts/youtube/login", json={"board_address": BOARD})
    assert reply.status_code == 200
    return str(reply.json()["login_url"])


def google_decides(h: Harness, login_url: str, choices: GoogleChoices = GoogleChoices()) -> str:
    """Fill in the pretend Google's page and press a button. Gives the address it sends the
    browser back to."""
    asked_for = parse_qs(urlsplit(login_url).query)
    form: dict[str, str | list[str]] = {
        name: asked_for[name][0]
        for name in (
            "client_id",
            "redirect_uri",
            "response_type",
            "scope",
            "state",
            "code_challenge",
            "code_challenge_method",
        )
    }
    form["account"] = choices.account
    form["lifetime"] = choices.lifetime
    form["long_lived"] = choices.long_lived
    form["granted_scope"] = list(choices.permissions)
    form["decision"] = choices.decision
    reply = h.pretend.post("/o/oauth2/v2/auth", data=form, follow_redirects=False)
    assert reply.status_code == 303
    return reply.headers["location"]


def come_back(h: Harness, callback_address: str) -> CallbackReply:
    parts = urlsplit(callback_address)
    reply = h.simone.get(f"{parts.path}?{parts.query}", follow_redirects=False)
    return CallbackReply(reply.status_code, reply.headers.get("location", ""), reply.text)


def log_in(h: Harness, choices: GoogleChoices = GoogleChoices()) -> CallbackReply:
    """A whole login: Connect, the choices on Google's page, and the way back to Simone."""
    return come_back(h, google_decides(h, start_login(h), choices))


def account_now(h: Harness) -> dict[str, object]:
    reply = h.simone.get("/connected-accounts")
    assert reply.status_code == 200
    youtube: dict[str, object] = reply.json()["youtube"]
    return youtube


def assert_ended_on_board(reply: CallbackReply, result: str) -> None:
    assert reply.status_code == 303
    assert reply.location == result_address(result)


def assert_plain_did_not_finish_page(reply: CallbackReply) -> None:
    assert reply.status_code == 400
    assert f'<a href="{BOARD}/?page=connected-accounts">Go back to the board</a>' in reply.body
    assert LOGIN_DID_NOT_FINISH_PAGE_SENTENCE in reply.body
    assert "<script" not in reply.body.lower()


def disconnect(h: Harness) -> None:
    h.simone.post("/connected-accounts/youtube/disconnect")


def saved_channel_id(h: Harness) -> str | None:
    h.session.rollback()
    saved = get_connected_account(h.session, "youtube")
    return None if saved is None else saved.channel_id


# --- the page's state ---------------------------------------------------------------------------


def test_nothing_connected_gives_exactly_this_reply(harness: Harness) -> None:
    assert harness.simone.get("/connected-accounts").json() == {
        "youtube": EMPTY_ACCOUNT,
        "instagram": {"state": "connected", "username": PRETEND_USERNAME},
    }


@pytest.mark.parametrize(
    ("changes", "state", "requests_sent"),
    [
        ({"INSTAGRAM_ACCESS_TOKEN": ""}, "token_missing", 0),
        ({"INSTAGRAM_ACCESS_TOKEN": REFUSED_TOKEN}, "token_refused", 1),
        # The test database may never reach the real Instagram, but the server still starts.
        ({"SIMONE_PRETEND_INSTAGRAM_URL": ""}, "test_database_needs_pretend", 0),
    ],
)
def test_the_page_says_what_is_wrong_with_instagram_and_youtube_still_works(
    harness_builder: HarnessBuilder, changes: dict[str, str], state: str, requests_sent: int
) -> None:
    h = harness_builder.start(changes)
    log_in(h)

    reply = h.simone.get("/connected-accounts").json()

    assert reply["instagram"] == {"state": state, "username": None}
    assert reply["youtube"]["state"] == "connected"
    assert len(h.instagram.paths) == requests_sent


@pytest.mark.parametrize("error", [httpx2.ConnectTimeout("slow"), RuntimeError(INSTAGRAM_TOKEN)])
def test_instagram_out_of_reach_never_breaks_the_page_or_logs_the_token(
    harness: Harness, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    def fail(path: str) -> None:
        raise error

    harness.instagram.before_request = fail
    reply = harness.simone.get("/connected-accounts")
    assert reply.json()["instagram"] == {"state": "unreachable", "username": None}
    assert INSTAGRAM_TOKEN not in caplog.text


def test_opening_the_page_again_soon_does_not_ask_instagram_again(harness: Harness) -> None:
    for _ in range(3):
        harness.simone.get("/connected-accounts")
    assert len(harness.instagram.paths) == 1


def test_missing_keys_win_over_everything_and_are_named(harness_builder: HarnessBuilder) -> None:
    both = harness_builder.start({"YOUTUBE_CLIENT_ID": "", "YOUTUBE_CLIENT_SECRET": ""})
    assert account_now(both)["state"] == "keys_missing"
    assert account_now(both)["missing_settings"] == ["YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET"]
    one = harness_builder.start({"YOUTUBE_CLIENT_SECRET": ""})
    assert account_now(one)["missing_settings"] == ["YOUTUBE_CLIENT_SECRET"]


def test_missing_keys_win_even_when_a_login_is_saved(harness_builder: HarnessBuilder) -> None:
    h = harness_builder.start({"YOUTUBE_CLIENT_ID": ""})
    save_login(h, channel_id="UC1", expires_at=h.now() + timedelta(days=5))
    assert account_now(h)["state"] == "keys_missing"


def save_login(
    h: Harness,
    *,
    channel_id: str = "UC-pretend-sample",
    refresh_token: str | None = "refresh-saved",
    expires_at: datetime | None,
) -> None:
    save_connected_account(
        h.session,
        platform="youtube",
        channel_id=channel_id,
        channel_title="sample",
        channel_handle="@example_channel",
        refresh_token=refresh_token,
        login_expires_at=expires_at,
    )


def test_a_saved_login_with_plenty_of_time_left_is_connected(harness: Harness) -> None:
    expires_at = harness.now() + timedelta(days=5)
    save_login(harness, expires_at=expires_at)
    account = account_now(harness)
    assert account == {
        **EMPTY_ACCOUNT,
        "state": "connected",
        "channel_title": "sample",
        "channel_handle": "@example_channel",
        "login_expires_at": account["login_expires_at"],
        "reconnect_soon": False,
    }
    assert datetime.fromisoformat(str(account["login_expires_at"])) == expires_at


def test_under_two_days_left_means_reconnect_soon(harness: Harness) -> None:
    save_login(harness, expires_at=harness.now() + timedelta(days=2) - timedelta(seconds=1))
    assert account_now(harness)["reconnect_soon"] is True
    assert account_now(harness)["state"] == "connected"


def test_exactly_two_days_left_is_not_yet_reconnect_soon(harness: Harness) -> None:
    save_login(harness, expires_at=harness.now() + timedelta(days=2))
    assert account_now(harness)["reconnect_soon"] is False


def test_a_login_with_no_limit_is_connected_and_never_reconnect_soon(harness: Harness) -> None:
    save_login(harness, expires_at=None)
    account = account_now(harness)
    assert account["state"] == "connected"
    assert account["login_expires_at"] is None
    assert account["reconnect_soon"] is False


def test_a_login_whose_time_has_passed_has_run_out(harness: Harness) -> None:
    save_login(harness, expires_at=harness.now() + timedelta(days=1))
    harness.now.move_forward(timedelta(days=1))
    account = account_now(harness)
    assert account["state"] == "login_ran_out"
    assert account["reconnect_soon"] is False
    assert account["channel_title"] == "sample"


def test_a_row_with_no_stored_login_has_run_out(harness: Harness) -> None:
    save_login(harness, refresh_token=None, expires_at=None)
    assert account_now(harness)["state"] == "login_ran_out"


# --- connecting, with every result -------------------------------------------------------------


def test_the_login_address_goes_to_google_with_the_return_address(harness: Harness) -> None:
    login_url = start_login(harness)
    parts = urlsplit(login_url)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == f"{PRETEND_ADDRESS}/o/oauth2/v2/auth"
    assert parse_qs(parts.query)["redirect_uri"] == [RETURN_ADDRESS]


def test_a_full_login_connects_and_the_reply_to_the_board_holds_only_the_result(
    harness: Harness,
) -> None:
    reply = log_in(harness)
    assert_ended_on_board(reply, "connected")
    account = account_now(harness)
    assert account["state"] == "connected"
    assert account["channel_title"] == "sample"
    assert account["channel_handle"] == "@example_channel"
    expires_at = datetime.fromisoformat(str(account["login_expires_at"]))
    assert abs(expires_at - (harness.now() + timedelta(days=7))) < timedelta(seconds=5)
    assert account["reconnect_soon"] is False
    harness.session.rollback()
    saved = get_connected_account(harness.session, "youtube")
    assert saved is not None
    assert saved.refresh_token is not None
    assert saved.refresh_token.startswith("pretend-refresh-")


def test_a_login_with_a_day_left_asks_to_reconnect_soon(harness: Harness) -> None:
    log_in(harness, GoogleChoices(lifetime=ONE_DAY_LOGIN))
    assert account_now(harness)["reconnect_soon"] is True


def test_a_login_with_no_stated_limit_connects_with_no_run_out_time(harness: Harness) -> None:
    log_in(harness, GoogleChoices(lifetime="not_stated"))
    account = account_now(harness)
    assert account["state"] == "connected"
    assert account["login_expires_at"] is None


def test_a_channel_with_no_handle_connects(harness: Harness) -> None:
    log_in(harness, GoogleChoices(account="no_handle"))
    assert account_now(harness)["channel_handle"] is None


def test_cancelling_on_google_returns_cancelled_and_saves_nothing(harness: Harness) -> None:
    assert_ended_on_board(log_in(harness, GoogleChoices(decision="cancel")), "cancelled")
    assert account_now(harness) == EMPTY_ACCOUNT


def test_one_permission_left_unticked_saves_nothing(harness: Harness) -> None:
    reply = log_in(harness, GoogleChoices(permissions=(UPLOAD,)))
    assert_ended_on_board(reply, "permission_missing")
    assert account_now(harness) == EMPTY_ACCOUNT


def test_no_long_lived_login_saves_nothing(harness: Harness) -> None:
    assert_ended_on_board(log_in(harness, GoogleChoices(long_lived="no")), "no_long_lived_login")
    assert account_now(harness) == EMPTY_ACCOUNT


def test_an_account_without_a_channel_saves_nothing(harness: Harness) -> None:
    assert_ended_on_board(log_in(harness, GoogleChoices(account="no_channel")), "no_channel")
    assert account_now(harness) == EMPTY_ACCOUNT


def test_keys_google_refuses_give_keys_refused(harness_builder: HarnessBuilder) -> None:
    h = harness_builder.start({"YOUTUBE_CLIENT_SECRET": "wrong-secret"})
    assert_ended_on_board(log_in(h), "keys_refused")
    assert account_now(h)["state"] == "not_connected"


def test_google_down_gives_google_unreachable(harness_builder: HarnessBuilder) -> None:
    h = harness_builder.start(other_transport=RefusingTransport())
    assert_ended_on_board(log_in(h), "google_unreachable")
    assert account_now(h)["state"] == "not_connected"


def test_google_saying_no_gives_google_refused(harness_builder: HarnessBuilder) -> None:
    h = harness_builder.start(other_transport=GoogleRefusesTransport())
    assert_ended_on_board(log_in(h), "google_refused")


def test_an_error_on_the_way_back_other_than_cancelling_gives_google_refused(
    harness: Harness,
) -> None:
    state = parse_qs(urlsplit(start_login(harness)).query)["state"][0]
    reply = come_back(harness, f"{RETURN_ADDRESS}?error=server_error&state={state}")
    assert_ended_on_board(reply, "google_refused")


def test_a_return_with_no_code_gives_google_refused(harness: Harness) -> None:
    state = parse_qs(urlsplit(start_login(harness)).query)["state"][0]
    assert_ended_on_board(come_back(harness, f"{RETURN_ADDRESS}?state={state}"), "google_refused")


def test_an_unexpected_error_still_ends_the_attempt_and_the_next_login_works(
    harness_builder: HarnessBuilder,
) -> None:
    h = harness_builder.start(other_transport=BrokenTransport())
    assert_ended_on_board(log_in(h), "google_refused")
    h.simone.post("/connected-accounts/youtube/disconnect")
    assert account_now(h)["state"] == "not_connected"


def test_the_callback_after_an_exchange_failure_cannot_be_used_again(harness: Harness) -> None:
    login_url = start_login(harness)
    callback_address = google_decides(harness, login_url, GoogleChoices(permissions=(UPLOAD,)))
    assert_ended_on_board(come_back(harness, callback_address), "permission_missing")
    assert_plain_did_not_finish_page(come_back(harness, callback_address))


# --- returns that match nothing --------------------------------------------------------------


def test_a_repeated_callback_gets_the_plain_page_and_changes_nothing(harness: Harness) -> None:
    callback_address = google_decides(harness, start_login(harness))
    assert_ended_on_board(come_back(harness, callback_address), "connected")
    assert_plain_did_not_finish_page(come_back(harness, callback_address))
    assert account_now(harness)["state"] == "connected"


def test_a_state_that_matches_nothing_gets_the_plain_page_with_nothing_echoed(
    harness: Harness,
) -> None:
    reply = come_back(harness, f"{RETURN_ADDRESS}?state=nothing-like-this&code=secret-code-123")
    assert_plain_did_not_finish_page(reply)
    assert "nothing-like-this" not in reply.body
    assert "secret-code-123" not in reply.body


def test_a_return_with_no_state_gets_the_plain_page(harness: Harness) -> None:
    assert_plain_did_not_finish_page(come_back(harness, f"{RETURN_ADDRESS}?code=abc"))
    assert_plain_did_not_finish_page(come_back(harness, RETURN_ADDRESS))


def test_a_return_after_ten_minutes_gets_the_plain_page(harness: Harness) -> None:
    callback_address = google_decides(harness, start_login(harness))
    harness.attempt_clock.seconds += 600
    assert_plain_did_not_finish_page(come_back(harness, callback_address))
    assert account_now(harness)["state"] == "not_connected"


def test_the_plain_page_is_html(harness: Harness) -> None:
    reply = harness.simone.get(f"{CALLBACK_PATH}?state=none", follow_redirects=False)
    assert reply.headers["content-type"].startswith("text/html")


# --- another channel, Switch ------------------------------------------------------------------


def connect_sample_then_log_in_as_second(h: Harness) -> CallbackReply:
    log_in(h)
    return log_in(h, GoogleChoices(account="second"))


def test_another_channel_waits_and_the_saved_one_is_kept(harness: Harness) -> None:
    reply = connect_sample_then_log_in_as_second(harness)
    assert_ended_on_board(reply, "other_channel")
    account = account_now(harness)
    assert account["channel_title"] == "sample"
    assert account["other_channel"] == {"title": "Second channel", "handle": "@second_channel"}
    assert saved_channel_id(harness) == "UC-pretend-sample"


def test_looking_at_the_page_does_not_use_up_the_waiting_channel(harness: Harness) -> None:
    connect_sample_then_log_in_as_second(harness)
    assert account_now(harness)["other_channel"] is not None
    assert account_now(harness)["other_channel"] is not None


def test_switch_saves_the_waiting_channel_and_can_only_be_used_once(harness: Harness) -> None:
    connect_sample_then_log_in_as_second(harness)
    assert harness.simone.post("/connected-accounts/youtube/switch").status_code == 204
    account = account_now(harness)
    assert account["channel_title"] == "Second channel"
    assert account["other_channel"] is None
    assert saved_channel_id(harness) == "UC-pretend-second"
    again = harness.simone.post("/connected-accounts/youtube/switch")
    assert again.status_code == 409


def test_switch_replaces_the_saved_login_and_its_run_out_time(harness: Harness) -> None:
    log_in(harness)
    log_in(harness, GoogleChoices(account="second", lifetime=ONE_DAY_LOGIN))
    harness.simone.post("/connected-accounts/youtube/switch")
    account = account_now(harness)
    assert account["reconnect_soon"] is True
    harness.session.rollback()
    saved = get_connected_account(harness.session, "youtube")
    assert saved is not None
    assert saved.refresh_token is not None
    assert saved.channel_handle == "@second_channel"


def test_switch_with_nothing_waiting_is_refused(harness: Harness) -> None:
    reply = harness.simone.post("/connected-accounts/youtube/switch")
    assert reply.status_code == 409
    assert isinstance(reply.json()["error"], str)


def test_switch_fails_after_the_waiting_channel_s_ten_minutes(harness: Harness) -> None:
    connect_sample_then_log_in_as_second(harness)
    harness.attempt_clock.seconds += 599
    assert account_now(harness)["other_channel"] is not None
    harness.attempt_clock.seconds += 1
    assert account_now(harness)["other_channel"] is None
    assert harness.simone.post("/connected-accounts/youtube/switch").status_code == 409
    assert saved_channel_id(harness) == "UC-pretend-sample"


def test_a_newer_other_channel_replaces_the_waiting_one(harness: Harness) -> None:
    log_in(harness)
    log_in(harness, GoogleChoices(account="second"))
    log_in(harness, GoogleChoices(account="no_handle"))
    assert account_now(harness)["other_channel"] == {
        "title": "Channel with no handle",
        "handle": None,
    }


def test_logging_in_to_the_same_channel_again_replaces_the_login(harness: Harness) -> None:
    log_in(harness, GoogleChoices(lifetime=ONE_DAY_LOGIN))
    harness.session.rollback()
    first = get_connected_account(harness.session, "youtube")
    assert_ended_on_board(log_in(harness), "connected")
    harness.session.rollback()
    second = get_connected_account(harness.session, "youtube")
    assert first is not None and second is not None
    assert second.refresh_token != first.refresh_token
    account = account_now(harness)
    assert account["reconnect_soon"] is False
    assert account["other_channel"] is None


def test_a_different_channel_waits_even_when_the_saved_login_has_run_out(
    harness: Harness,
) -> None:
    log_in(harness, GoogleChoices(lifetime=ONE_DAY_LOGIN))
    harness.now.move_forward(timedelta(days=2))
    assert account_now(harness)["state"] == "login_ran_out"
    assert_ended_on_board(log_in(harness, GoogleChoices(account="second")), "other_channel")
    assert saved_channel_id(harness) == "UC-pretend-sample"
    assert account_now(harness)["state"] == "login_ran_out"


def test_the_same_channel_reconnects_after_the_login_ran_out(harness: Harness) -> None:
    log_in(harness, GoogleChoices(lifetime=ONE_DAY_LOGIN))
    harness.now.move_forward(timedelta(days=2))
    assert_ended_on_board(log_in(harness), "connected")
    assert account_now(harness)["state"] == "connected"


# --- disconnecting -------------------------------------------------------------------------------


def test_disconnect_forgets_the_login(harness: Harness) -> None:
    log_in(harness)
    assert harness.simone.post("/connected-accounts/youtube/disconnect").status_code == 204
    assert account_now(harness) == EMPTY_ACCOUNT
    assert saved_channel_id(harness) is None


def test_disconnect_with_nothing_connected_still_answers_204(harness: Harness) -> None:
    assert harness.simone.post("/connected-accounts/youtube/disconnect").status_code == 204


def test_after_disconnect_any_channel_connects(harness: Harness) -> None:
    log_in(harness)
    harness.simone.post("/connected-accounts/youtube/disconnect")
    assert_ended_on_board(log_in(harness, GoogleChoices(account="second")), "connected")
    assert account_now(harness)["channel_title"] == "Second channel"


def test_disconnect_drops_the_waiting_channel(harness: Harness) -> None:
    connect_sample_then_log_in_as_second(harness)
    harness.simone.post("/connected-accounts/youtube/disconnect")
    assert account_now(harness)["other_channel"] is None
    assert harness.simone.post("/connected-accounts/youtube/switch").status_code == 409


def test_disconnect_while_a_login_is_open_stops_the_late_return(harness: Harness) -> None:
    callback_address = google_decides(harness, start_login(harness))
    harness.simone.post("/connected-accounts/youtube/disconnect")
    assert_plain_did_not_finish_page(come_back(harness, callback_address))
    assert account_now(harness) == EMPTY_ACCOUNT


def test_disconnect_while_the_code_is_being_exchanged_saves_nothing(harness: Harness) -> None:
    callback_address = google_decides(harness, start_login(harness))
    harness.transport.after_reply = lambda: disconnect(harness)
    reply = come_back(harness, callback_address)
    harness.transport.after_reply = None
    assert_plain_did_not_finish_page(reply)
    assert account_now(harness) == EMPTY_ACCOUNT
    assert saved_channel_id(harness) is None


def test_disconnect_while_a_different_channel_is_being_checked_holds_nothing(
    harness: Harness,
) -> None:
    log_in(harness)
    callback_address = google_decides(
        harness, start_login(harness), GoogleChoices(account="second")
    )
    harness.transport.after_reply = lambda: disconnect(harness)
    reply = come_back(harness, callback_address)
    harness.transport.after_reply = None
    assert_plain_did_not_finish_page(reply)
    assert account_now(harness) == EMPTY_ACCOUNT


# --- the login route's refusals -----------------------------------------------------------------


def test_a_board_address_that_is_not_allowed_is_refused_and_starts_nothing(
    harness: Harness,
) -> None:
    reply = harness.simone.post(
        "/connected-accounts/youtube/login", json={"board_address": "http://evil.example"}
    )
    assert reply.status_code == 400
    assert reply.json() == {"error": BOARD_ADDRESS_NOT_ALLOWED}
    assert harness.transport.sent_addresses == []


@pytest.mark.parametrize("body", [{}, {"board_address": 5}, {"board_address": None}])
def test_a_wrong_login_body_gets_its_own_message(harness: Harness, body: dict[str, object]) -> None:
    reply = harness.simone.post("/connected-accounts/youtube/login", json=body)
    assert reply.status_code == 400
    assert reply.json() == {"error": BOARD_ADDRESS_NEEDED}


def test_a_login_body_that_is_not_json_gets_its_own_message(harness: Harness) -> None:
    reply = harness.simone.post(
        "/connected-accounts/youtube/login",
        content=b"not json",
        headers={"content-type": "application/json"},
    )
    assert reply.status_code == 400
    assert reply.json() == {"error": BOARD_ADDRESS_NEEDED}


def test_the_topic_route_still_answers_with_the_topic_message(harness: Harness) -> None:
    from core.api.models import TOPIC_ERROR

    reply = harness.simone.post("/briefs", json={})
    assert reply.status_code == 400
    assert reply.json() == {"error": TOPIC_ERROR}


def test_login_with_keys_missing_is_refused_naming_them(harness_builder: HarnessBuilder) -> None:
    h = harness_builder.start({"YOUTUBE_CLIENT_ID": "", "YOUTUBE_CLIENT_SECRET": ""})
    reply = h.simone.post("/connected-accounts/youtube/login", json={"board_address": BOARD})
    assert reply.status_code == 409
    assert "YOUTUBE_CLIENT_ID" in reply.json()["error"]
    assert "YOUTUBE_CLIENT_SECRET" in reply.json()["error"]


def test_the_test_database_without_a_pretend_google_is_refused_and_nothing_is_sent(
    harness_builder: HarnessBuilder,
) -> None:
    h = harness_builder.start({"SIMONE_PRETEND_YOUTUBE_URL": ""})
    reply = h.simone.post("/connected-accounts/youtube/login", json={"board_address": BOARD})
    assert reply.status_code == 409
    assert "simone_test" in reply.json()["error"]
    assert h.transport.sent_addresses == []
    assert account_now(h)["state"] == "not_connected"


# --- the API document and secret-free replies ---------------------------------------------------


def test_the_callback_is_left_out_of_the_api_document(harness: Harness) -> None:
    paths = harness.simone.get("/openapi.json").json()["paths"]
    assert CALLBACK_PATH not in paths
    assert {
        "/connected-accounts",
        "/connected-accounts/youtube/login",
        "/connected-accounts/youtube/switch",
        "/connected-accounts/youtube/disconnect",
    } <= set(paths)


def test_no_reply_holds_a_token_a_code_or_the_secret(harness: Harness) -> None:
    login_url = start_login(harness)
    callback_address = google_decides(harness, login_url)
    code = parse_qs(urlsplit(callback_address).query)["code"][0]
    state = parse_qs(urlsplit(callback_address).query)["state"][0]
    callback = come_back(harness, callback_address)
    log_in(harness, GoogleChoices(account="second"))
    replies = [
        callback.location,
        callback.body,
        harness.simone.get("/connected-accounts").text,
        harness.simone.post("/connected-accounts/youtube/switch").text,
        harness.simone.post("/connected-accounts/youtube/disconnect").text,
        harness.simone.get(f"{CALLBACK_PATH}?state={state}&code={code}").text,
    ]
    tokens = re.findall(
        r"pretend-(?:access|refresh)-[\w-]+", " ".join(harness.transport.reply_texts)
    )
    assert tokens
    for reply in replies:
        for secret in (code, state, CLIENT_SECRET, *tokens):
            assert secret not in reply
    assert CLIENT_SECRET not in login_url
    assert not any(token in login_url for token in tokens)


# --- logs ------------------------------------------------------------------------------------


@pytest.fixture
def secret_free_logs(caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    """Logging at INFO with the secret-free filters installed, as the server runs."""
    caplog.set_level(logging.INFO)
    caplog.set_level(logging.WARNING, logger="httpx")  # the test client's own lines
    remove_filters = install_secret_free_logs(PRETEND_ADDRESS)
    yield
    remove_filters()


def test_a_full_login_leaves_no_secret_and_no_google_address_in_any_log(
    harness: Harness, caplog: pytest.LogCaptureFixture, secret_free_logs: None
) -> None:
    login_url = start_login(harness)
    callback_address = google_decides(harness, login_url)
    query = parse_qs(urlsplit(callback_address).query)
    assert_ended_on_board(come_back(harness, callback_address), "connected")
    log_in(harness, GoogleChoices(account="second"))
    harness.simone.post("/connected-accounts/youtube/switch")
    tokens = re.findall(
        r"pretend-(?:access|refresh)-[\w-]+", " ".join(harness.transport.reply_texts)
    )
    forbidden = [query["code"][0], query["state"][0], CLIENT_SECRET, "127.0.0.1:8002", *tokens]
    assert tokens
    logged = " ".join(
        f"{record.name} {record.getMessage()} {record.args}" for record in caplog.records
    )
    for text in forbidden:
        assert text not in logged


# --- other websites cannot press the buttons ---------------------------------------------------

THE_THREE_BUTTONS = (
    ("/connected-accounts/youtube/login", {"board_address": BOARD}),
    ("/connected-accounts/youtube/switch", None),
    ("/connected-accounts/youtube/disconnect", None),
)


@pytest.mark.parametrize(("path", "body"), THE_THREE_BUTTONS)
def test_a_foreign_website_cannot_press_a_button_and_nothing_changes(
    harness: Harness, path: str, body: dict[str, str] | None
) -> None:
    connect_sample_then_log_in_as_second(harness)
    before = account_now(harness)
    reply = harness.simone.post(path, json=body, headers={"Origin": "http://evil.example"})
    assert reply.status_code == 403
    assert reply.json() == {"error": FOREIGN_ORIGIN_REFUSED}
    assert account_now(harness) == before
    assert saved_channel_id(harness) == "UC-pretend-sample"
    assert harness.simone.post("/connected-accounts/youtube/switch").status_code == 204


@pytest.mark.parametrize(("path", "body"), THE_THREE_BUTTONS)
@pytest.mark.parametrize(
    "origin", [BOARD, f"http://localhost:{SIMONE_PORT}", f"http://127.0.0.1:{SIMONE_PORT}"]
)
def test_the_board_and_the_server_s_own_pages_may_press_the_buttons(
    harness: Harness, path: str, body: dict[str, str] | None, origin: str
) -> None:
    reply = harness.simone.post(path, json=body, headers={"Origin": origin})
    assert reply.status_code != 403


# --- the channel decision and the save are one step -------------------------------------------


@contextmanager
def action_beside_first_statement(
    engine: sa.Engine, *, event_name: str, statement_contains: str, action: Callable[[], None]
) -> Iterator[None]:
    """Run ``action`` once, on its own thread, around the first database statement that
    contains ``statement_contains`` (``event_name`` says before or after it ran). The statement
    waits up to half a second for the action, so an action that needs Simone's lock simply does
    not finish in that time."""
    has_run = threading.Event()

    def run_action_once(connection: object, cursor: object, statement: str, *rest: object) -> None:
        if statement_contains in statement and not has_run.is_set():
            has_run.set()
            worker = threading.Thread(target=action)
            worker.start()
            worker.join(timeout=0.5)

    sa.event.listen(engine, event_name, run_action_once)
    try:
        yield
    finally:
        sa.event.remove(engine, event_name, run_action_once)


def finish_the_return(h: Harness, callback_address: str) -> None:
    come_back(h, callback_address)


def test_two_logins_to_different_channels_finishing_together_connect_one_and_hold_the_other(
    harness_builder: HarnessBuilder, migrated_engine: sa.Engine
) -> None:
    h = harness_builder.start()
    first_return = google_decides(h, start_login(h), GoogleChoices(account="sample"))
    second_return = google_decides(h, start_login(h), GoogleChoices(account="second"))
    with action_beside_first_statement(
        migrated_engine,
        event_name="after_cursor_execute",
        statement_contains="FROM connected_accounts",
        action=lambda: finish_the_return(h, second_return),
    ):
        come_back(h, first_return)
    time.sleep(0.2)
    account = account_now(h)
    assert account["channel_title"] == "sample"
    assert account["other_channel"] == {"title": "Second channel", "handle": "@second_channel"}
    assert saved_channel_id(h) == "UC-pretend-sample"


def test_disconnect_pressed_during_a_switch_ends_disconnected(
    harness_builder: HarnessBuilder, migrated_engine: sa.Engine
) -> None:
    h = harness_builder.start()
    connect_sample_then_log_in_as_second(h)
    switcher = threading.Thread(target=lambda: h.simone.post("/connected-accounts/youtube/switch"))
    with action_beside_first_statement(
        migrated_engine,
        event_name="before_cursor_execute",
        statement_contains="INSERT INTO connected_accounts",
        action=lambda: disconnect(h),
    ):
        switcher.start()
        switcher.join()
    time.sleep(0.2)
    assert saved_channel_id(h) is None
    assert account_now(h) == EMPTY_ACCOUNT


@contextmanager
def saving_fails(engine: sa.Engine) -> Iterator[None]:
    """Every write of the saved login fails, as if the database went away."""

    def refuse_to_write(
        cursor: object, statement: str, parameters: object, context: object
    ) -> bool | None:
        if "INSERT INTO connected_accounts" in statement:
            raise psycopg.OperationalError("the database went away")
        return None

    sa.event.listen(engine, "do_execute", refuse_to_write, retval=True)
    try:
        yield
    finally:
        sa.event.remove(engine, "do_execute", refuse_to_write)


def test_a_failed_switch_save_keeps_the_waiting_login_for_another_try(
    harness_builder: HarnessBuilder, migrated_engine: sa.Engine
) -> None:
    h = harness_builder.start()
    connect_sample_then_log_in_as_second(h)
    failing_client = TestClient(h.simone.app, base_url=THIS_COMPUTER, raise_server_exceptions=False)
    with saving_fails(migrated_engine):
        assert failing_client.post("/connected-accounts/youtube/switch").status_code == 500
    assert account_now(h)["other_channel"] is not None
    assert h.simone.post("/connected-accounts/youtube/switch").status_code == 204
    assert saved_channel_id(h) == "UC-pretend-second"


def test_a_database_failure_during_switch_logs_no_refresh_token(
    harness_builder: HarnessBuilder,
    migrated_engine: sa.Engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    h = harness_builder.start()
    connect_sample_then_log_in_as_second(h)
    refresh_tokens = re.findall(r"pretend-refresh-[\w-]+", " ".join(h.transport.reply_texts))
    assert refresh_tokens
    caplog.set_level(logging.DEBUG)
    failing_client = TestClient(h.simone.app, base_url=THIS_COMPUTER, raise_server_exceptions=False)
    with saving_fails(migrated_engine):
        failing_client.post("/connected-accounts/youtube/switch")
    logged = " ".join(f"{record.getMessage()} {record.exc_text}" for record in caplog.records)
    assert "went away" in logged  # the failure itself was logged
    for token in refresh_tokens:
        assert token not in logged


# --- a refusal leaves a trace, with no Google text --------------------------------------------


def refusal_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.name.startswith("agents.publisher")
    ]


def test_google_refusing_the_token_step_logs_one_line_with_step_status_and_failure(
    harness_builder: HarnessBuilder, caplog: pytest.LogCaptureFixture
) -> None:
    h = harness_builder.start(other_transport=GoogleRefusesTransport())
    caplog.set_level(logging.INFO)
    log_in_url = start_login(h)
    callback = come_back(
        h,
        f"{RETURN_ADDRESS}?code=SECRET-CODE&state={parse_qs(urlsplit(log_in_url).query)['state'][0]}",
    )
    assert_ended_on_board(callback, "google_refused")
    lines = refusal_lines(caplog)
    assert len(lines) == 1
    assert "token_exchange" in lines[0]
    assert "400" in lines[0]
    assert "google_refused" in lines[0]
    for forbidden in ("SECRET-CODE", "invalid_grant", "127.0.0.1", CLIENT_SECRET):
        assert forbidden not in lines[0]


def test_google_being_unreachable_logs_one_line_with_no_status(
    harness_builder: HarnessBuilder, caplog: pytest.LogCaptureFixture
) -> None:
    h = harness_builder.start(other_transport=RefusingTransport())
    caplog.set_level(logging.INFO)
    assert_ended_on_board(log_in(h), "google_unreachable")
    lines = refusal_lines(caplog)
    assert len(lines) == 1
    assert "token_exchange" in lines[0]
    assert "google_unreachable" in lines[0]
    assert "no_reply" in lines[0]
