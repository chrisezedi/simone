"""The pretend Instagram answers the way the real one did on 2026-12-25, with nothing sent to the
internet."""

from collections.abc import Iterator
from pathlib import Path

import httpx2
import pytest
from fastapi.testclient import TestClient

from agents.publisher.temporary_video_link import open_link_on_this_computer
from tests.pretend_instagram.pretend_server import (
    PRETEND_ACCOUNT_ID,
    REFUSED_TOKEN,
    create_pretend_instagram,
)

GRAPH = {"Authorization": "Bearer token-1"}


@pytest.fixture
def video_link(tmp_path: Path) -> Iterator[str]:
    video_path = tmp_path / "video.mp4"
    video_path.write_bytes(b"video")
    with open_link_on_this_computer(video_path) as link:
        assert link is not None
        yield link


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_pretend_instagram(), follow_redirects=False)


def create_container(client: TestClient, video_link: str, **changes: str) -> httpx2.Response:
    form = {"media_type": "REELS", "video_url": video_link, "caption": "Hello", **changes}
    return client.post(f"/v27.0/{PRETEND_ACCOUNT_ID}/media", data=form, headers=GRAPH)


def publish(client: TestClient, container_id: str) -> httpx2.Response:
    return client.post(
        f"/v27.0/{PRETEND_ACCOUNT_ID}/media_publish",
        data={"creation_id": container_id},
        headers=GRAPH,
    )


def status_of(client: TestClient, container_id: str) -> str:
    query = {"fields": "status_code,status"}
    reply = client.get(f"/v27.0/{container_id}", params=query, headers=GRAPH)
    return str(reply.json()["status_code"])


def finished_container(client: TestClient, video_link: str) -> str:
    return str(create_container(client, video_link).json()["id"])


@pytest.mark.parametrize("headers", [{}, {"Authorization": f"Bearer {REFUSED_TOKEN}"}])
def test_a_missing_or_refused_token_gets_the_real_401(
    client: TestClient, headers: dict[str, str]
) -> None:
    reply = client.get("/v27.0/me/assigned_instagram_accounts", headers=headers)
    assert reply.status_code == 401
    assert reply.json()["error"]["type"] == "OAuthException"
    assert reply.json()["error"]["code"] == 190


def test_a_post_is_listed_only_once_it_is_published(client: TestClient, video_link: str) -> None:
    container_id = create_container(client, video_link, is_ai_generated="true").json()["id"]
    assert status_of(client, container_id) == "FINISHED"
    assert client.get("/pretend/posts").json() == []

    media_id = publish(client, container_id).json()["id"]

    assert status_of(client, container_id) == "PUBLISHED"
    query = {"fields": "permalink"}
    address = client.get(f"/v27.0/{media_id}", params=query, headers=GRAPH).json()["permalink"]
    assert client.get("/pretend/posts").json() == [
        {
            "caption": "Hello",
            "is_ai_generated": True,
            "received_bytes": 5,
            "address": address,
        }
    ]


def test_publishing_twice_or_too_early_is_refused(client: TestClient, video_link: str) -> None:
    client.post("/pretend/next-download-fails")
    assert publish(client, finished_container(client, video_link)).status_code == 400
    container_id = finished_container(client, video_link)
    assert publish(client, container_id).status_code == 200
    assert publish(client, container_id).status_code == 400
    assert len(client.get("/pretend/posts").json()) == 1


def test_an_unknown_container_gets_code_100_subcode_33(client: TestClient) -> None:
    reply = client.get("/v27.0/999", params={"fields": "status_code"}, headers=GRAPH)
    assert reply.status_code == 400
    error = reply.json()["error"]
    assert (error["code"], error["error_subcode"]) == (100, 33)


@pytest.mark.parametrize(
    ("what_goes_wrong", "statuses"),
    [
        ("next-download-fails", ["ERROR", "FINISHED", "FINISHED"]),
        ("next-two-downloads-fail", ["ERROR", "ERROR", "FINISHED"]),
    ],
)
def test_the_next_downloads_can_fail(
    client: TestClient, video_link: str, what_goes_wrong: str, statuses: list[str]
) -> None:
    client.post(f"/pretend/{what_goes_wrong}")
    given = [status_of(client, finished_container(client, video_link)) for _ in range(3)]
    assert given == statuses


def test_a_link_without_a_video_ends_as_an_error(client: TestClient, video_link: str) -> None:
    container_id = finished_container(client, f"{video_link}-wrong")
    assert status_of(client, container_id) == "ERROR"


def test_the_next_publish_answer_can_be_lost_after_publishing(
    client: TestClient, video_link: str
) -> None:
    client.post("/pretend/next-publish-answer-is-lost")
    container_id = finished_container(client, video_link)
    assert publish(client, container_id).status_code == 500
    assert status_of(client, container_id) == "PUBLISHED"
    assert len(client.get("/pretend/posts").json()) == 1
    assert publish(client, finished_container(client, video_link)).status_code == 200


def test_the_next_publish_can_answer_an_unknown_error_though_the_reel_is_out(
    client: TestClient, video_link: str
) -> None:
    client.post("/pretend/next-publish-answers-unknown-error")
    container_id = finished_container(client, video_link)
    reply = publish(client, container_id)
    assert (reply.status_code, reply.json()["error"]["code"]) == (400, 1)
    assert status_of(client, container_id) == "PUBLISHED"


def test_the_next_publish_can_hit_the_daily_limit_and_leave_the_reel_unpublished(
    client: TestClient, video_link: str
) -> None:
    client.post("/pretend/next-publish-hits-the-daily-limit")
    container_id = finished_container(client, video_link)
    reply = publish(client, container_id)
    assert (reply.status_code, reply.json()["error"]["error_subcode"]) == (400, 2207042)
    assert status_of(client, container_id) == "FINISHED"
    assert publish(client, container_id).status_code == 200


def test_a_caption_over_2200_characters_is_refused(client: TestClient, video_link: str) -> None:
    reply = create_container(client, video_link, caption="x" * 2201)
    assert reply.status_code == 400
    assert reply.json()["error"]["error_subcode"] == 2207010
