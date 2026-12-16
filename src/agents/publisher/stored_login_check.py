"""Is the stored login still good? Trade the saved long-lived login for an access token.

The saved refresh token goes to Google's token address and, when Google agrees, an access token
(Google's short-lived pass for one job) comes back. It is handed to the caller and never kept
here. Missing Google keys in ``.env`` are the caller's to check first (it names them to the
owner), so this takes Simone's keys. "Keys" always means those ``.env`` keys; Google's short-lived
pass is always the "access token".

No database session is open while Google is asked. Only when Google says a new login is needed
is the saved refresh token emptied, and only if it is still the token that was tried. Nothing
secret is logged: failures leave the one line ``google_failures`` writes.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum

import httpx2
from pydantic import BaseModel, ConfigDict, ValidationError

from agents.publisher.google_addresses import GoogleAddresses
from agents.publisher.google_failures import GoogleFailure, log_google_failure
from agents.publisher.google_login import (
    REFUSED_KEYS_ERROR,
    YouTubeKeys,
    read_google_error_name,
)
from agents.publisher.google_request import send_to_google
from core.db.connected_accounts_repo import (
    SocialPlatform,
    empty_refresh_token_if_still,
    get_connected_account,
)
from core.db.connection import SessionFactory

logger = logging.getLogger(__name__)

STORED_LOGIN_STEP_NAME = "stored_login_check"
YOUTUBE_PLATFORM: SocialPlatform = "youtube"
# Google's words for "this stored login will never work again; log in anew".
LOGIN_NEEDED_ERRORS = frozenset({"invalid_grant", "unauthorized_client"})


class StoredLoginProblem(StrEnum):
    """Why the stored login cannot be used right now."""

    LOGIN_NEEDED = "login_needed"  # nothing saved, run out, or Google will not accept it
    KEYS_REFUSED = "keys_refused"  # Google does not accept Simone's own keys from ``.env``
    GOOGLE_UNREACHABLE = "google_unreachable"  # timeout, a 5xx, or anything unexpected


@dataclass(frozen=True)
class StoredLoginWorks:
    """The stored login works. The access token never shows when printed."""

    access_token: str = field(repr=False)


class _AccessTokenReply(BaseModel):
    model_config = ConfigDict(extra="ignore")

    access_token: str | None = None


def check_stored_login(
    keys: YouTubeKeys,
    addresses: GoogleAddresses,
    *,
    session_factory: SessionFactory,
    http_client: httpx2.Client,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> StoredLoginWorks | StoredLoginProblem:
    """Trade the saved YouTube login for an access token, or say why that cannot be done.

    A login that is missing, emptied, or past its run-out time needs a login without asking
    Google (and nothing is emptied: Google did not say so).
    """
    with session_factory() as session:
        account = get_connected_account(session, YOUTUBE_PLATFORM)
    if account is None or account.refresh_token is None:
        return StoredLoginProblem.LOGIN_NEEDED
    if account.login_expires_at is not None and account.login_expires_at <= now():
        return StoredLoginProblem.LOGIN_NEEDED
    refresh_token = account.refresh_token
    outcome = _ask_google_for_an_access_token(keys, addresses, refresh_token, http_client)
    if outcome is StoredLoginProblem.LOGIN_NEEDED:
        _empty_the_stored_token_if_unchanged(session_factory, refresh_token)
    return outcome


def _ask_google_for_an_access_token(
    keys: YouTubeKeys,
    addresses: GoogleAddresses,
    refresh_token: str,
    http_client: httpx2.Client,
) -> StoredLoginWorks | StoredLoginProblem:
    """The one call to Google. The secret and the token travel in the request body only."""
    try:
        response = send_to_google(
            http_client,
            STORED_LOGIN_STEP_NAME,
            "POST",
            addresses.token,
            form={
                "client_id": keys.client_id,
                "client_secret": keys.client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
        )
    except Exception as unexpected_error:
        # Only the kind of error is logged: its text could hold the token or the secret.
        logger.error(
            "the stored login check ended unexpectedly (%s)", type(unexpected_error).__name__
        )
        return StoredLoginProblem.GOOGLE_UNREACHABLE
    if isinstance(response, GoogleFailure):
        return StoredLoginProblem.GOOGLE_UNREACHABLE
    if response.status_code == 200:
        return _access_token_from_good_reply(response)
    return _problem_for_refusal(response)


def _access_token_from_good_reply(
    response: httpx2.Response,
) -> StoredLoginWorks | StoredLoginProblem:
    try:
        reply = _AccessTokenReply.model_validate_json(response.content)
    except ValidationError:
        reply = _AccessTokenReply()
    if not reply.access_token:
        log_google_failure(
            STORED_LOGIN_STEP_NAME, response.status_code, GoogleFailure.GOOGLE_UNREACHABLE
        )
        return StoredLoginProblem.GOOGLE_UNREACHABLE
    return StoredLoginWorks(access_token=reply.access_token)


def _problem_for_refusal(response: httpx2.Response) -> StoredLoginProblem:
    """Name a reply that is not a 200. Only Google's short error word is looked at."""
    error_name = read_google_error_name(response)
    if error_name in LOGIN_NEEDED_ERRORS:
        log_google_failure(
            STORED_LOGIN_STEP_NAME, response.status_code, GoogleFailure.GOOGLE_REFUSED
        )
        return StoredLoginProblem.LOGIN_NEEDED
    if error_name == REFUSED_KEYS_ERROR:
        log_google_failure(STORED_LOGIN_STEP_NAME, response.status_code, GoogleFailure.KEYS_REFUSED)
        return StoredLoginProblem.KEYS_REFUSED
    log_google_failure(
        STORED_LOGIN_STEP_NAME, response.status_code, GoogleFailure.GOOGLE_UNREACHABLE
    )
    return StoredLoginProblem.GOOGLE_UNREACHABLE


def _empty_the_stored_token_if_unchanged(
    session_factory: SessionFactory, tried_refresh_token: str
) -> None:
    with session_factory() as session:
        empty_refresh_token_if_still(session, YOUTUBE_PLATFORM, tried_refresh_token)
