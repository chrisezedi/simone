"""Reading the logged-in channel. No network: an httpx2 MockTransport plays YouTube."""

import logging
from collections.abc import Callable

import httpx2
import pytest

from agents.publisher.google_addresses import GoogleAddresses
from agents.publisher.google_failures import GoogleFailure
from agents.publisher.youtube_channel import NoChannel, YouTubeChannel, read_logged_in_channel

ADDRESSES = GoogleAddresses(
    login_page="https://accounts.example/auth",
    token="https://tokens.example/token",
    youtube_api="https://yt.example/youtube/v3",
    video_upload="https://yt.example/upload/youtube/v3/videos",
)
Handler = Callable[[httpx2.Request], httpx2.Response]


def read(handler: Handler) -> YouTubeChannel | NoChannel | GoogleFailure:
    return read_logged_in_channel(
        ADDRESSES,
        access_token="access-AAA",
        http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
    )


def reply_with(status: int, body: object) -> Handler:
    return lambda request: httpx2.Response(status, json=body)


def test_the_channel_is_read_with_the_access_token() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(
            200,
            json={
                "items": [
                    {
                        "id": "UC123",
                        "snippet": {"title": "subspace", "customUrl": "@example_channel"},
                    }
                ]
            },
        )

    assert read(handler) == YouTubeChannel(
        channel_id="UC123", title="subspace", handle="@example_channel"
    )
    (request,) = seen
    assert request.url.path == "/youtube/v3/channels"
    assert dict(request.url.params) == {"part": "snippet", "mine": "true"}
    assert request.headers["Authorization"] == "Bearer access-AAA"
    assert "access-AAA" not in str(request.url)


def test_a_channel_without_a_handle_has_none() -> None:
    result = read(reply_with(200, {"items": [{"id": "UC1", "snippet": {"title": "t"}}]}))
    assert result == YouTubeChannel(channel_id="UC1", title="t", handle=None)


@pytest.mark.parametrize("body", [{}, {"items": []}, {"kind": "youtube#channelListResponse"}])
def test_a_google_account_without_a_channel_gives_no_channel(body: object) -> None:
    assert read(reply_with(200, body)) == NoChannel()


@pytest.mark.parametrize("status", [500, 503])
def test_server_errors_mean_unreachable(status: int) -> None:
    assert read(reply_with(status, {})) is GoogleFailure.GOOGLE_UNREACHABLE


def test_timeouts_and_connection_errors_mean_unreachable() -> None:
    def times_out(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectTimeout("slow", request=request)

    def cannot_connect(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("down", request=request)

    assert read(times_out) is GoogleFailure.GOOGLE_UNREACHABLE
    assert read(cannot_connect) is GoogleFailure.GOOGLE_UNREACHABLE


@pytest.mark.parametrize(
    "response",
    [
        httpx2.Response(401, json={"error": {"message": "bad token"}}),
        httpx2.Response(403, json={}),
        httpx2.Response(200, content=b"not json"),
        httpx2.Response(200, json={"items": "oops"}),
        httpx2.Response(200, json={"items": [{"snippet": {"title": "no id"}}]}),
        httpx2.Response(200, json={"items": [{"id": "UC1"}]}),
        httpx2.Response(302, headers={"Location": "https://evil.example/"}),
    ],
)
def test_everything_else_means_google_refused(response: httpx2.Response) -> None:
    assert read(lambda request: response) is GoogleFailure.GOOGLE_REFUSED


def test_the_call_has_a_ten_second_timeout() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json={})

    read(handler)
    assert seen[0].extensions["timeout"]["read"] == 10.0


def test_the_access_token_never_reaches_a_log(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    read(reply_with(200, {}))
    assert "access-AAA" not in caplog.text
