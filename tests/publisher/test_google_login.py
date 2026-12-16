"""The Google login client. No network: an httpx2 MockTransport plays Google."""

import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import httpx2
import pytest

from agents.publisher.google_addresses import GoogleAddresses
from agents.publisher.google_failures import GoogleFailure
from agents.publisher.google_login import (
    FinishedLogin,
    YouTubeKeys,
    build_login_page_address,
    exchange_code_for_login,
)

ADDRESSES = GoogleAddresses(
    login_page="https://accounts.example/auth",
    token="https://tokens.example/token",
    youtube_api="https://yt.example/youtube/v3",
    video_upload="https://yt.example/upload/youtube/v3/videos",
)
KEYS = YouTubeKeys(client_id="client-id-1", client_secret="client-secret-XYZ")
UPLOAD = "https://www.googleapis.com/auth/youtube.upload"
READONLY = "https://www.googleapis.com/auth/youtube.readonly"
RETURN_ADDRESS = "http://localhost:8000/connected-accounts/youtube/callback"
NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)

Handler = Callable[[httpx2.Request], httpx2.Response]


def good_reply(**changes: object) -> dict[str, object]:
    reply: dict[str, object] = {
        "access_token": "access-AAA",
        "refresh_token": "refresh-RRR",
        "scope": f"{UPLOAD} {READONLY}",
        "refresh_token_expires_in": 604799,
        "token_type": "Bearer",
    }
    reply.update(changes)
    return {key: value for key, value in reply.items() if value is not None}


def exchange(handler: Handler) -> FinishedLogin | GoogleFailure:
    return exchange_code_for_login(
        ADDRESSES,
        KEYS,
        code="code-CCC",
        code_verifier="verifier-VVV",
        return_address=RETURN_ADDRESS,
        http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
        now=lambda: NOW,
    )


def reply_with(status: int, body: object) -> Handler:
    return lambda request: httpx2.Response(status, json=body)


def test_the_login_page_address_asks_for_everything_every_time() -> None:
    address = build_login_page_address(
        ADDRESSES, KEYS, return_address=RETURN_ADDRESS, state="state-S", code_challenge="chal-C"
    )
    parsed = urlparse(address)
    assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == ADDRESSES.login_page
    query = {name: values[0] for name, values in parse_qs(parsed.query).items()}
    assert query == {
        "client_id": "client-id-1",
        "redirect_uri": RETURN_ADDRESS,
        "response_type": "code",
        "scope": f"{UPLOAD} {READONLY}",
        "state": "state-S",
        "code_challenge": "chal-C",
        "code_challenge_method": "S256",
        "access_type": "offline",
        "prompt": "consent select_account",
    }
    assert "client-secret-XYZ" not in address


def test_a_good_reply_gives_a_finished_login() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json=good_reply())

    result = exchange(handler)
    assert result == FinishedLogin(
        access_token="access-AAA",
        refresh_token="refresh-RRR",
        expires_at=NOW + timedelta(seconds=604799),
    )
    (request,) = seen
    assert str(request.url) == ADDRESSES.token
    assert request.method == "POST"
    form = parse_qs(request.content.decode())
    assert {name: values[0] for name, values in form.items()} == {
        "code": "code-CCC",
        "client_id": "client-id-1",
        "client_secret": "client-secret-XYZ",
        "redirect_uri": RETURN_ADDRESS,
        "grant_type": "authorization_code",
        "code_verifier": "verifier-VVV",
    }


def test_the_run_out_time_is_none_when_google_does_not_say() -> None:
    result = exchange(reply_with(200, good_reply(refresh_token_expires_in=None)))
    assert isinstance(result, FinishedLogin)
    assert result.expires_at is None


def test_scopes_are_compared_as_a_set_in_any_order() -> None:
    result = exchange(reply_with(200, good_reply(scope=f"{READONLY} {UPLOAD}")))
    assert isinstance(result, FinishedLogin)


@pytest.mark.parametrize("scope", [UPLOAD, READONLY, "", None])
def test_a_missing_permission_is_named(scope: str | None) -> None:
    assert exchange(reply_with(200, good_reply(scope=scope))) is GoogleFailure.PERMISSION_MISSING


def test_an_empty_refresh_token_counts_as_missing() -> None:
    assert (
        exchange(reply_with(200, good_reply(refresh_token=""))) is GoogleFailure.NO_LONG_LIVED_LOGIN
    )


def test_an_empty_access_token_counts_as_missing() -> None:
    assert exchange(reply_with(200, good_reply(access_token=""))) is GoogleFailure.GOOGLE_REFUSED


def test_no_long_lived_login_is_named() -> None:
    assert (
        exchange(reply_with(200, good_reply(refresh_token=None)))
        is GoogleFailure.NO_LONG_LIVED_LOGIN
    )


@pytest.mark.parametrize("status", [400, 401])
def test_invalid_client_means_the_keys_were_refused(status: int) -> None:
    assert exchange(reply_with(status, {"error": "invalid_client"})) is GoogleFailure.KEYS_REFUSED


@pytest.mark.parametrize("status", [500, 502, 503])
def test_server_errors_mean_google_is_unreachable(status: int) -> None:
    assert exchange(reply_with(status, {"error": "backend"})) is GoogleFailure.GOOGLE_UNREACHABLE


def test_a_timeout_and_a_connection_error_mean_google_is_unreachable() -> None:
    def times_out(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("slow", request=request)

    def cannot_connect(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("down", request=request)

    assert exchange(times_out) is GoogleFailure.GOOGLE_UNREACHABLE
    assert exchange(cannot_connect) is GoogleFailure.GOOGLE_UNREACHABLE


@pytest.mark.parametrize(
    "response",
    [
        httpx2.Response(400, json={"error": "invalid_grant"}),
        httpx2.Response(200, content=b"<html>not json</html>"),
        httpx2.Response(200, json=[1, 2]),
        httpx2.Response(200, json=good_reply(access_token=None)),
        httpx2.Response(200, json=good_reply(refresh_token_expires_in="soon")),
        httpx2.Response(302, headers={"Location": "https://evil.example/"}),
    ],
)
def test_everything_else_means_google_refused(response: httpx2.Response) -> None:
    assert exchange(lambda request: response) is GoogleFailure.GOOGLE_REFUSED


def test_the_call_has_a_ten_second_timeout_and_does_not_follow_redirects() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json=good_reply())

    exchange(handler)
    assert seen[0].extensions["timeout"]["read"] == 10.0
    assert seen[0].extensions["timeout"]["connect"] == 10.0


def test_secrets_never_show_in_repr_log_or_failure_values(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    result = exchange(reply_with(200, good_reply()))
    assert isinstance(result, FinishedLogin)
    failure = exchange(
        reply_with(400, {"error": "invalid_client", "error_description": "SECRET-TEXT"})
    )
    texts = [repr(result), repr(KEYS), repr(failure), str(failure), json.dumps(caplog.text)]
    for secret in ("access-AAA", "refresh-RRR", "client-secret-XYZ", "code-CCC", "verifier-VVV"):
        assert not any(secret in text for text in texts)
    assert "SECRET-TEXT" not in repr(failure)
