"""The Connected accounts routes: see which YouTube channel and Instagram account Simone posts to,
log in with Google, switch to another channel, and disconnect.

Instagram has no login here: its access token is a setting in ``.env``.

Nothing here puts a token, code, key or text from Google in a reply. The way back to the board
holds only the page name and one fixed result word.
"""

import html
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Literal
from urllib.parse import quote

import httpx2
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel

from agents.publisher.google_addresses import (
    GoogleAddresses,
    TestDatabaseNeedsPretendGoogleError,
    choose_google_addresses,
)
from agents.publisher.google_failures import GoogleFailure, log_google_failure
from agents.publisher.google_login import (
    FinishedLogin,
    YouTubeKeys,
    build_login_page_address,
    exchange_code_for_login,
)
from agents.publisher.google_request import new_google_http_client
from agents.publisher.instagram_account import InstagramAccount
from agents.publisher.instagram_connection import InstagramConnection, WhyInstagramUnavailable
from agents.publisher.login_attempts import (
    LoginAttempt,
    LoginAttempts,
    LoginOutcome,
    WaitingLogin,
)
from agents.publisher.youtube_channel import NoChannel, YouTubeChannel, read_logged_in_channel
from core.api.board_only_requests import board_only_guard
from core.api.models import ErrorOut
from core.config import Settings
from core.db.connected_accounts_repo import (
    ConnectedAccount,
    SocialPlatform,
    forget_connected_account,
    get_connected_account,
    save_connected_account,
)
from core.db.connection import SessionFactory

logger = logging.getLogger(__name__)

LOGIN_PATH = "/connected-accounts/youtube/login"
GOOGLE_RETURN_PATH = "/connected-accounts/youtube/callback"
BOARD_ADDRESS_NEEDED = "The login request needs a board_address."
BOARD_ADDRESS_NOT_ALLOWED = "That board address isn't one this server allows."
LOGIN_PAGE_STEP_NAME = "login_page"
LOGIN_DID_NOT_FINISH_PAGE_SENTENCE = "This login didn't finish. Go back to the board and try again."
TEST_DATABASE_WITHOUT_PRETEND_GOOGLE = (
    "This server uses the test database (simone_test), so it won't talk to the real Google. "
    "Set SIMONE_PRETEND_YOUTUBE_URL to the pretend Google."
)
NO_CHANNEL_WAITING = "No other channel is waiting. Log in again."
RECONNECT_SOON_WITHIN = timedelta(days=2)
YOUTUBE_PLATFORM: SocialPlatform = "youtube"


class LoginResult(StrEnum):
    """The only words the way back to the board can carry."""

    CONNECTED = "connected"
    CANCELLED = "cancelled"
    PERMISSION_MISSING = "permission_missing"
    NO_LONG_LIVED_LOGIN = "no_long_lived_login"
    NO_CHANNEL = "no_channel"
    OTHER_CHANNEL = "other_channel"
    KEYS_REFUSED = "keys_refused"
    GOOGLE_UNREACHABLE = "google_unreachable"
    GOOGLE_REFUSED = "google_refused"


RESULT_FOR_FAILURE = {
    GoogleFailure.PERMISSION_MISSING: LoginResult.PERMISSION_MISSING,
    GoogleFailure.NO_LONG_LIVED_LOGIN: LoginResult.NO_LONG_LIVED_LOGIN,
    GoogleFailure.KEYS_REFUSED: LoginResult.KEYS_REFUSED,
    GoogleFailure.GOOGLE_UNREACHABLE: LoginResult.GOOGLE_UNREACHABLE,
    GoogleFailure.GOOGLE_REFUSED: LoginResult.GOOGLE_REFUSED,
}


class OtherChannelOut(BaseModel):
    """A different channel's login waiting for the owner to press Switch."""

    title: str
    handle: str | None


YouTubeAccountState = Literal["keys_missing", "not_connected", "connected", "login_ran_out"]


class YouTubeAccountOut(BaseModel):
    """What the page shows for YouTube. ``state`` means:

    - ``keys_missing``: a Google key is not set in ``.env``; ``missing_settings`` names them.
    - ``not_connected``: keys are set but no login is saved.
    - ``connected``: a login is saved and has not run out.
    - ``login_ran_out``: a login is saved but has no long-lived part left or its time passed.
    """

    state: YouTubeAccountState
    missing_settings: list[str]
    channel_title: str | None
    channel_handle: str | None
    login_expires_at: datetime | None
    reconnect_soon: bool
    other_channel: OtherChannelOut | None


InstagramAccountState = Literal[
    "token_missing",
    "test_database_needs_pretend",
    "connected",
    "token_refused",
    "no_account",
    "unreachable",
]


class InstagramAccountOut(BaseModel):
    """What the page shows for Instagram. ``state`` means:

    - ``token_missing``: INSTAGRAM_ACCESS_TOKEN is not set in ``.env``.
    - ``test_database_needs_pretend``: this server uses the test database without the pretend
      Instagram, so it may not ask the real one.
    - ``connected``: the token posts to ``username``.
    - ``token_refused``: Instagram doesn't accept the token.
    - ``no_account``: Instagram accepts the token, but it posts to no account.
    - ``unreachable``: Instagram gave no usable answer.
    """

    state: InstagramAccountState
    username: str | None  # without the @; None unless connected


class ConnectedAccountsOut(BaseModel):
    youtube: YouTubeAccountOut
    instagram: InstagramAccountOut


class LoginRequest(BaseModel):
    board_address: str


class LoginAddressOut(BaseModel):
    login_url: str


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass
class ConnectedAccountsDependencies:
    """What the routes and posting jobs use that tests replace: the HTTP clients that talk to
    Google and to Instagram, the clock, the login attempts in progress, and the wait between
    questions to Instagram."""

    google_http_client: httpx2.Client = field(default_factory=new_google_http_client)
    now: Callable[[], datetime] = _utc_now
    login_attempts: LoginAttempts = field(default_factory=LoginAttempts)
    instagram_http_client: httpx2.Client = field(default_factory=httpx2.Client)
    sleep: Callable[[float], None] = time.sleep


def missing_youtube_settings(settings: Settings) -> list[str]:
    """The names of the YouTube settings that are not set."""
    missing = []
    if settings.youtube_client_id is None:
        missing.append("YOUTUBE_CLIENT_ID")
    if settings.youtube_client_secret is None:
        missing.append("YOUTUBE_CLIENT_SECRET")
    return missing


def youtube_keys_or_none(settings: Settings) -> YouTubeKeys | None:
    if settings.youtube_client_id is None or settings.youtube_client_secret is None:
        return None
    return YouTubeKeys(
        client_id=settings.youtube_client_id, client_secret=settings.youtube_client_secret
    )


def _return_address(settings: Settings) -> str:
    """Where Google sends the browser back to; the same in both steps of the login."""
    return f"http://localhost:{settings.port}{GOOGLE_RETURN_PATH}"


def google_addresses_or_none(settings: Settings) -> GoogleAddresses | None:
    """Google's addresses, or None when the test-database guard refuses to choose them."""
    try:
        return choose_google_addresses(settings)
    except TestDatabaseNeedsPretendGoogleError:
        return None


def _login_has_run_out(account: ConnectedAccount, now: datetime) -> bool:
    if account.refresh_token is None:
        return True
    return account.login_expires_at is not None and account.login_expires_at <= now


def youtube_account_state(
    settings: Settings, account: ConnectedAccount | None, now: datetime
) -> YouTubeAccountState:
    """Whether the saved YouTube login can be used, without asking Google."""
    if missing_youtube_settings(settings):
        return "keys_missing"
    if account is None:
        return "not_connected"
    return "login_ran_out" if _login_has_run_out(account, now) else "connected"


def _other_channel_out(waiting_login: WaitingLogin | None) -> OtherChannelOut | None:
    if waiting_login is None:
        return None
    return OtherChannelOut(title=waiting_login.channel.title, handle=waiting_login.channel.handle)


def _reconnect_soon(account: ConnectedAccount | None, now: datetime) -> bool:
    """Connected with under two days left. False when Google gave no limit."""
    if account is None or _login_has_run_out(account, now) or account.login_expires_at is None:
        return False
    return account.login_expires_at - now < RECONNECT_SOON_WITHIN


def _youtube_account_out(
    settings: Settings,
    account: ConnectedAccount | None,
    waiting_login: WaitingLogin | None,
    now: datetime,
) -> YouTubeAccountOut:
    return YouTubeAccountOut(
        state=youtube_account_state(settings, account, now),
        missing_settings=missing_youtube_settings(settings),
        channel_title=None if account is None else account.channel_title,
        channel_handle=None if account is None else account.channel_handle,
        login_expires_at=None if account is None else account.login_expires_at,
        reconnect_soon=_reconnect_soon(account, now),
        other_channel=_other_channel_out(waiting_login),
    )


_INSTAGRAM_STATE_WITHOUT_ACCOUNT: dict[WhyInstagramUnavailable, InstagramAccountState] = {
    WhyInstagramUnavailable.TOKEN_MISSING: "token_missing",
    WhyInstagramUnavailable.TEST_DATABASE_NEEDS_PRETEND: "test_database_needs_pretend",
    WhyInstagramUnavailable.TOKEN_REFUSED: "token_refused",
    WhyInstagramUnavailable.NO_ACCOUNT: "no_account",
    WhyInstagramUnavailable.UNREACHABLE: "unreachable",
}


def _instagram_account_out(
    account: InstagramAccount | WhyInstagramUnavailable,
) -> InstagramAccountOut:
    if isinstance(account, InstagramAccount):
        return InstagramAccountOut(state="connected", username=account.username)
    return InstagramAccountOut(state=_INSTAGRAM_STATE_WITHOUT_ACCOUNT[account], username=None)


def board_address_is_allowed(settings: Settings, board_address: str) -> bool:
    return board_address in settings.cors_origins


def _back_to_the_board(attempt: LoginAttempt, result: LoginResult) -> RedirectResponse:
    """Where the browser goes after the login: the video whose Post button started it, or else the
    Connected accounts page (also for ``other_channel``, whose choice is made there). Built only
    from the allowed board address, the stored brief id and a fixed result word."""
    if attempt.brief_id is not None and result is not LoginResult.OTHER_CHANNEL:
        video = quote(attempt.brief_id, safe="")
        return RedirectResponse(
            f"{attempt.board_address}/?video={video}&login={result.value}", status_code=303
        )
    return RedirectResponse(
        f"{attempt.board_address}/?page=connected-accounts&login={result.value}", status_code=303
    )


def _login_did_not_finish_page(settings: Settings) -> HTMLResponse:
    """The plain page for a return that matches no login attempt. Nothing from the request: the
    link back to the board comes from the settings alone."""
    link_back = ""
    if settings.cors_origins:
        board_page = html.escape(f"{settings.cors_origins[0]}/?page=connected-accounts")
        link_back = f'<p><a href="{board_page}">Go back to the board</a></p>'
    return HTMLResponse(
        f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>Simone</title>"
        f"</head><body><p>{LOGIN_DID_NOT_FINISH_PAGE_SENTENCE}</p>{link_back}</body></html>",
        status_code=400,
    )


def _save_login(
    session_factory: SessionFactory, login: FinishedLogin, channel: YouTubeChannel
) -> None:
    """Save the login and channel together, replacing whatever was saved."""
    with session_factory() as session:
        save_connected_account(
            session,
            platform=YOUTUBE_PLATFORM,
            channel_id=channel.channel_id,
            channel_title=channel.title,
            channel_handle=channel.handle,
            refresh_token=login.refresh_token,
            login_expires_at=login.expires_at,
        )


@dataclass(frozen=True)
class _LoginFinisher:
    """Everything the way back from Google needs, so each step stays small."""

    settings: Settings
    session_factory: SessionFactory
    http_client: httpx2.Client
    now: Callable[[], datetime]
    attempts: LoginAttempts

    def finish(self, attempt: LoginAttempt, code: str | None, error: str | None) -> Response:
        """Finish one attempt whatever happens, so it never stays open."""
        try:
            result = self._complete_login_with_google(attempt, code, error)
        except Exception as unexpected_error:
            # Only the kind of error is logged: its text could hold a token or a database value.
            logger.error("a login ended unexpectedly (%s)", type(unexpected_error).__name__)
            result = LoginResult.GOOGLE_REFUSED
        finally:
            self.attempts.end_attempt(attempt)
        if result is None:
            return _login_did_not_finish_page(self.settings)
        return _back_to_the_board(attempt, result)

    def _complete_login_with_google(
        self, attempt: LoginAttempt, code: str | None, error: str | None
    ) -> LoginResult | None:
        """The result to show, or None when the attempt was forgotten (Disconnect) meanwhile."""
        if error is not None:
            if error == "access_denied":
                return LoginResult.CANCELLED
            log_google_failure(LOGIN_PAGE_STEP_NAME, None, GoogleFailure.GOOGLE_REFUSED)
            return LoginResult.GOOGLE_REFUSED
        keys = youtube_keys_or_none(self.settings)
        addresses = google_addresses_or_none(self.settings)
        if not code or keys is None or addresses is None:
            return LoginResult.GOOGLE_REFUSED
        login = exchange_code_for_login(
            addresses,
            keys,
            code=code,
            code_verifier=attempt.code_verifier,
            return_address=attempt.return_address,
            http_client=self.http_client,
            now=self.now,
        )
        if isinstance(login, GoogleFailure):
            return RESULT_FOR_FAILURE[login]
        channel = read_logged_in_channel(
            addresses, access_token=login.access_token, http_client=self.http_client
        )
        if isinstance(channel, NoChannel):
            return LoginResult.NO_CHANNEL
        if isinstance(channel, GoogleFailure):
            return RESULT_FOR_FAILURE[channel]
        outcome = self.attempts.save_login_if_still_wanted(
            attempt, lambda: self._save_login_or_wait_for_switch(login, channel)
        )
        return _RESULT_FOR_OUTCOME[outcome]

    def _save_login_or_wait_for_switch(
        self, login: FinishedLogin, channel: YouTubeChannel
    ) -> WaitingLogin | None:
        """Runs under the attempts lock, with no talking to Google. Same channel, or none saved
        yet: save and give back None. A different channel: give back the login to wait for
        Switch."""
        with self.session_factory() as session:
            saved = get_connected_account(session, YOUTUBE_PLATFORM)
        if saved is None or saved.channel_id == channel.channel_id:
            _save_login(self.session_factory, login, channel)
            return None
        return WaitingLogin(login, channel)


_RESULT_FOR_OUTCOME = {
    LoginOutcome.SAVED: LoginResult.CONNECTED,
    LoginOutcome.WAITING_FOR_SWITCH: LoginResult.OTHER_CHANNEL,
    LoginOutcome.FORGOTTEN: None,
}


def require_youtube_keys_and_google_addresses(
    settings: Settings,
) -> tuple[YouTubeKeys, GoogleAddresses]:
    """The Google keys from ``.env`` and the Google addresses to talk to, or a 409 in plain words
    naming what is missing (the keys, or the pretend Google when on the test database)."""
    keys = youtube_keys_or_none(settings)
    if keys is None:
        missing = ", ".join(missing_youtube_settings(settings))
        raise HTTPException(status_code=409, detail=f"Add these to .env first: {missing}.")
    addresses = google_addresses_or_none(settings)
    if addresses is None:
        raise HTTPException(status_code=409, detail=TEST_DATABASE_WITHOUT_PRETEND_GOOGLE)
    return keys, addresses


def start_google_login(
    settings: Settings, attempts: LoginAttempts, board_address: str, brief_id: str | None = None
) -> LoginAddressOut:
    """Check everything that can be refused, then start an attempt and build Google's address.
    Nothing is started, and nothing is sent to Google, when a check fails. ``brief_id`` is the
    video whose Post button started the login, so the way back reopens it."""
    if not board_address_is_allowed(settings, board_address):
        raise HTTPException(status_code=400, detail=BOARD_ADDRESS_NOT_ALLOWED)
    keys, addresses = require_youtube_keys_and_google_addresses(settings)
    return_address = _return_address(settings)
    started = attempts.start(return_address, board_address, brief_id)
    return LoginAddressOut(
        login_url=build_login_page_address(
            addresses,
            keys,
            return_address=return_address,
            state=started.state,
            code_challenge=started.code_challenge,
        )
    )


def add_connected_accounts_routes(
    app: FastAPI,
    *,
    settings: Settings,
    session_factory: SessionFactory,
    dependencies: ConnectedAccountsDependencies,
    instagram: InstagramConnection,
) -> None:
    """Add the Connected accounts routes. Plain ``def`` routes, so waiting on Google or Instagram
    never blocks the server's event loop."""
    attempts = dependencies.login_attempts
    now = dependencies.now
    finisher = _LoginFinisher(
        settings, session_factory, dependencies.google_http_client, now, attempts
    )
    foreign_websites_refused = board_only_guard(settings)

    @app.get("/connected-accounts", response_model=ConnectedAccountsOut)
    def get_connected_accounts() -> ConnectedAccountsOut:
        """What the Connected accounts page shows for YouTube and Instagram."""
        with session_factory() as session:
            account = get_connected_account(session, YOUTUBE_PLATFORM)
        waiting_login = attempts.peek_waiting_login()
        return ConnectedAccountsOut(
            youtube=_youtube_account_out(settings, account, waiting_login, now()),
            instagram=_instagram_account_out(instagram.read()),
        )

    @app.post(
        LOGIN_PATH,
        dependencies=foreign_websites_refused,
        response_model=LoginAddressOut,
        responses={400: {"model": ErrorOut}, 403: {"model": ErrorOut}, 409: {"model": ErrorOut}},
    )
    def post_youtube_login(request: LoginRequest) -> LoginAddressOut:
        """The Google login address for the board to open. ``board_address`` is where Google's
        return sends the browser afterwards, and must be one of the allowed board addresses."""
        return start_google_login(settings, attempts, request.board_address)

    @app.get(GOOGLE_RETURN_PATH, include_in_schema=False)
    def get_youtube_callback(
        state: str | None = Query(default=None),
        code: str | None = Query(default=None),
        error: str | None = Query(default=None),
    ) -> Response:
        """Where Google sends the browser back to. Never documented: only Google calls it."""
        attempt = None if not state else attempts.take(state)
        if attempt is None:
            return _login_did_not_finish_page(settings)
        return finisher.finish(attempt, code, error)

    @app.post(
        "/connected-accounts/youtube/switch",
        dependencies=foreign_websites_refused,
        status_code=204,
        responses={403: {"model": ErrorOut}, 409: {"model": ErrorOut}},
    )
    def post_youtube_switch() -> Response:
        """Switch to the channel that is waiting, replacing the saved login."""
        was_switched = attempts.save_waiting_login_for_switch(
            lambda waiting_login: _save_login(
                session_factory, waiting_login.login, waiting_login.channel
            )
        )
        if not was_switched:
            raise HTTPException(status_code=409, detail=NO_CHANNEL_WAITING)
        return Response(status_code=204)

    @app.post(
        "/connected-accounts/youtube/disconnect",
        dependencies=foreign_websites_refused,
        status_code=204,
        responses={403: {"model": ErrorOut}},
    )
    def post_youtube_disconnect() -> Response:
        """Forget the saved login, the waiting channel and any login in progress. The attempts
        go first, so a late return from Google cannot connect again."""
        attempts.forget_everything()
        with session_factory() as session:
            forget_connected_account(session, YOUTUBE_PLATFORM)
        return Response(status_code=204)
