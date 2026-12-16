"""The Google login: build the login page address, then trade the returned code for a login.

Only the reply's own ``scope`` is trusted for what was granted (the callback's ``scope``
parameter is not). Nothing here keeps or prints a code, a key or a token beyond the result.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import httpx2
from pydantic import BaseModel, ConfigDict, ValidationError

from agents.publisher.google_addresses import GoogleAddresses
from agents.publisher.google_failures import GoogleFailure, log_google_failure
from agents.publisher.google_request import send_to_google

UPLOAD_PERMISSION = "https://www.googleapis.com/auth/youtube.upload"
READ_PERMISSION = "https://www.googleapis.com/auth/youtube.readonly"
REQUIRED_PERMISSIONS = frozenset({UPLOAD_PERMISSION, READ_PERMISSION})
LOGIN_PAGE_PERMISSIONS = f"{UPLOAD_PERMISSION} {READ_PERMISSION}"
REFUSED_KEYS_ERROR = "invalid_client"
TOKEN_STEP_NAME = "token_exchange"


@dataclass(frozen=True)
class YouTubeKeys:
    """The Google client keys from ``.env``. The secret never shows when printed."""

    client_id: str
    client_secret: str = field(repr=False)


@dataclass(frozen=True)
class FinishedLogin:
    """A login that passed every check in Google's reply. ``expires_at`` is when the long-lived
    login runs out, or None when Google did not say. Tokens never show when printed."""

    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    expires_at: datetime | None


class _TokenReply(BaseModel):
    """Google's token reply with every field optional until checked."""

    model_config = ConfigDict(extra="ignore")

    access_token: str | None = None
    refresh_token: str | None = None
    scope: str | None = None
    refresh_token_expires_in: int | None = None


class _ErrorReply(BaseModel):
    model_config = ConfigDict(extra="ignore")

    error: str | None = None


def build_login_page_address(
    addresses: GoogleAddresses,
    keys: YouTubeKeys,
    *,
    return_address: str,
    state: str,
    code_challenge: str,
) -> str:
    """The address the browser is sent to: long-lived access, account choice and consent every
    time, exactly the two permissions, and this attempt's state and PKCE challenge."""
    query = urlencode(
        {
            "client_id": keys.client_id,
            "redirect_uri": return_address,
            "response_type": "code",
            "scope": LOGIN_PAGE_PERMISSIONS,
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "access_type": "offline",
            "prompt": "consent select_account",
        }
    )
    return f"{addresses.login_page}?{query}"


def read_google_error_name(response: httpx2.Response) -> str | None:
    """The short error word in Google's refusal (such as ``invalid_grant``), or None when the
    reply holds none. Only the word is returned, never Google's longer text."""
    try:
        return _ErrorReply.model_validate_json(response.content).error
    except ValidationError:
        return None


def _failure_for_refused_reply(response: httpx2.Response) -> GoogleFailure:
    """KEYS_REFUSED when Google says invalid_client, else GOOGLE_REFUSED."""
    if read_google_error_name(response) == REFUSED_KEYS_ERROR:
        return GoogleFailure.KEYS_REFUSED
    return GoogleFailure.GOOGLE_REFUSED


def _finished_login_from_reply(
    reply: _TokenReply, now: Callable[[], datetime]
) -> FinishedLogin | GoogleFailure:
    """Run the checks on a readable reply: access token, both permissions, long-lived login.
    An empty token counts as missing."""
    if not reply.access_token:
        return GoogleFailure.GOOGLE_REFUSED
    granted_permissions = frozenset((reply.scope or "").split())
    if not REQUIRED_PERMISSIONS.issubset(granted_permissions):
        return GoogleFailure.PERMISSION_MISSING
    if not reply.refresh_token:
        return GoogleFailure.NO_LONG_LIVED_LOGIN
    expires_at = (
        None
        if reply.refresh_token_expires_in is None
        else now() + timedelta(seconds=reply.refresh_token_expires_in)
    )
    return FinishedLogin(
        access_token=reply.access_token,
        refresh_token=reply.refresh_token,
        expires_at=expires_at,
    )


def exchange_code_for_login(
    addresses: GoogleAddresses,
    keys: YouTubeKeys,
    *,
    code: str,
    code_verifier: str,
    return_address: str,
    http_client: httpx2.Client,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> FinishedLogin | GoogleFailure:
    """Trade the code Google returned for a login, with the same return address as the login
    page used. The secret and code travel in the request body, never in the address."""
    response = send_to_google(
        http_client,
        TOKEN_STEP_NAME,
        "POST",
        addresses.token,
        form={
            "code": code,
            "client_id": keys.client_id,
            "client_secret": keys.client_secret,
            "redirect_uri": return_address,
            "grant_type": "authorization_code",
            "code_verifier": code_verifier,
        },
    )
    if isinstance(response, GoogleFailure):
        return response
    if response.status_code != 200:
        refusal = _failure_for_refused_reply(response)
        log_google_failure(TOKEN_STEP_NAME, response.status_code, refusal)
        return refusal
    try:
        reply = _TokenReply.model_validate_json(response.content)
    except ValidationError:
        log_google_failure(TOKEN_STEP_NAME, response.status_code, GoogleFailure.GOOGLE_REFUSED)
        return GoogleFailure.GOOGLE_REFUSED
    finished_login = _finished_login_from_reply(reply, now)
    if isinstance(finished_login, GoogleFailure):
        log_google_failure(TOKEN_STEP_NAME, response.status_code, finished_login)
    return finished_login
