"""Openverse client tests. No network: an httpx2 MockTransport stands in for Openverse."""

from dataclasses import dataclass, field

import httpx2
import pytest

from simone.video.openverse_client import (
    OpenverseClient,
    OpenverseLimitReachedError,
    OpenverseUnavailableError,
)

Reply = httpx2.Response | Exception


@dataclass
class Harness:
    replies: list[Reply]
    requests: list[httpx2.Request] = field(default_factory=list)
    sleeps: list[float] = field(default_factory=list)

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def build(*replies: Reply) -> tuple[OpenverseClient, Harness]:
    harness = Harness(replies=list(replies))
    http = httpx2.Client(transport=httpx2.MockTransport(harness.handler))
    return OpenverseClient(http_client=http, sleep=harness.sleeps.append), harness


RESULT = {
    "id": "0fe6",
    "title": "Cat",
    "creator": "Lisa",
    "license": "by",
    "license_version": "2.0",
    "url": "https://live.staticflickr.com/x.jpg",
    "thumbnail": "https://api.openverse.org/v1/images/0fe6/thumb/",
    "width": 1024,
    "height": 667,
    "unknown_field": "ignored",
}


def test_a_search_asks_for_cc_photos_only_and_reads_the_results() -> None:
    client, harness = build(httpx2.Response(200, json={"result_count": 1, "results": [RESULT]}))
    [photo] = client.search_photos("cat table")
    assert (photo.id, photo.width, photo.license_version) == ("0fe6", 1024, "2.0")
    params = harness.requests[0].url.params
    assert params["q"] == "cat table"
    assert params["license"] == "by,cc0,pdm"
    assert params["category"] == "photograph"
    assert params["mature"] == "false"
    assert params["page_size"] == "20"
    assert harness.requests[0].headers["user-agent"] == "simone-video-agent/0.1"


def test_a_429_stops_at_once() -> None:
    client, harness = build(httpx2.Response(429))
    with pytest.raises(OpenverseLimitReachedError):
        client.search_photos("cat")
    assert len(harness.requests) == 1


def test_server_errors_are_retried_then_reported() -> None:
    client, harness = build(httpx2.Response(503), httpx2.ReadTimeout("slow"), httpx2.Response(502))
    with pytest.raises(OpenverseUnavailableError):
        client.search_photos("cat")
    assert harness.sleeps == [1.0, 4.0]


def test_a_retry_that_succeeds() -> None:
    client, _ = build(httpx2.Response(500), httpx2.Response(200, json={"results": []}))
    assert client.search_photos("cat") == []


def test_a_download_returns_the_bytes_or_none() -> None:
    client, _ = build(
        httpx2.Response(200, content=b"jpeg", headers={"content-type": "image/jpeg"}),
        httpx2.Response(404),
        httpx2.ConnectError("down"),
    )
    downloaded = client.download("https://x/1.jpg")
    assert downloaded is not None
    assert (downloaded.data, downloaded.content_type) == (b"jpeg", "image/jpeg")
    assert client.download("https://x/2.jpg") is None
    assert client.download("https://x/3.jpg") is None


def test_a_search_leaves_out_flickr_unless_asked() -> None:
    client, harness = build(
        httpx2.Response(200, json={"results": [{**RESULT, "source": "wikimedia"}]}),
        httpx2.Response(200, json={"results": [{**RESULT, "source": "flickr"}]}),
    )
    [narrowed] = client.search_photos("cat")
    assert narrowed.source == "wikimedia"
    assert harness.requests[0].url.params["excluded_source"] == "flickr"
    assert harness.requests[0].url.params["license"] == "by,cc0,pdm"

    [with_flickr] = client.search_photos("cat", allow_flickr=True)
    assert with_flickr.source == "flickr"
    assert "excluded_source" not in harness.requests[1].url.params
    assert harness.requests[1].url.params["license"] == "by,cc0,pdm"
