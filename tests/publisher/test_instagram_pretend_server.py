"""The pretend Instagram answers the way the real one did on 2026-12-25, with nothing sent to the
internet."""

import httpx2
import pytest
from fastapi.testclient import TestClient

from tests.pretend_instagram.pretend_server import (
    PRETEND_ACCOUNT_ID,
    REFUSED_TOKEN,
    create_pretend_instagram,
)

GRAPH = {"Authorization": "Bearer token-1"}


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_pretend_instagram(), follow_redirects=False)


def create_container(client: TestClient, **changes: str) -> httpx2.Response:
    form = {"media_type": "REELS", "upload_type": "resumable", "caption": "Hello", **changes}
    return client.post(f"/v27.0/{PRETEND_ACCOUNT_ID}/media", data=form, headers=GRAPH)


def upload(client: TestClient, address: str, content: bytes = b"video") -> httpx2.Response:
    headers = {"Authorization": "OAuth token-1", "offset": "0", "file_size": str(len(content))}
    return client.post(address, content=content, headers=headers)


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


def finished_container(client: TestClient) -> str:
    created = create_container(client).json()
    upload(client, created["uri"])
    return str(created["id"])


@pytest.mark.parametrize("headers", [{}, {"Authorization": f"Bearer {REFUSED_TOKEN}"}])
def test_a_missing_or_refused_token_gets_the_real_401(
    client: TestClient, headers: dict[str, str]
) -> None:
    reply = client.get("/v27.0/me/assigned_instagram_accounts", headers=headers)
    assert reply.status_code == 401
    assert reply.json()["error"]["type"] == "OAuthException"
    assert reply.json()["error"]["code"] == 190


def test_a_post_is_listed_only_once_it_is_published(client: TestClient) -> None:
    created = create_container(client, is_ai_generated="true").json()
    container_id = created["id"]
    assert status_of(client, container_id) == "IN_PROGRESS"
    assert upload(client, created["uri"]).json()["success"] is True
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
            "came_by_link": False,
            "address": address,
        }
    ]


def test_publishing_twice_or_too_early_is_refused(client: TestClient) -> None:
    assert publish(client, create_container(client).json()["id"]).status_code == 400
    container_id = finished_container(client)
    assert publish(client, container_id).status_code == 200
    assert publish(client, container_id).status_code == 400
    assert len(client.get("/pretend/posts").json()) == 1


def test_an_unknown_container_gets_code_100_subcode_33(client: TestClient) -> None:
    reply = client.get("/v27.0/999", params={"fields": "status_code"}, headers=GRAPH)
    assert reply.status_code == 400
    error = reply.json()["error"]
    assert (error["code"], error["error_subcode"]) == (100, 33)


@pytest.mark.parametrize(
    ("what_goes_wrong", "status_afterwards"),
    [
        ("next-upload-fails", "ERROR"),
        ("next-upload-answers-failed-but-finishes", "FINISHED"),
        ("next-upload-answers-failed-and-never-finishes", "IN_PROGRESS"),
    ],
)
def test_the_next_upload_can_be_answered_with_a_failure_once(
    client: TestClient, what_goes_wrong: str, status_afterwards: str
) -> None:
    client.post(f"/pretend/{what_goes_wrong}")
    created = create_container(client).json()
    refused = upload(client, created["uri"])
    assert refused.status_code == 400
    assert refused.json()["debug_info"] == {
        "retriable": False,
        "type": "ProcessingFailedError",
        "message": "Request processing failed",
    }
    assert status_of(client, created["id"]) == status_afterwards
    assert upload(client, create_container(client).json()["uri"]).status_code == 200


def test_the_next_three_uploads_can_fail(client: TestClient) -> None:
    client.post("/pretend/next-three-uploads-fail")
    answers = [upload(client, create_container(client).json()["uri"]) for _ in range(4)]
    assert [answer.status_code for answer in answers] == [400, 400, 400, 200]


def test_the_next_publish_answer_can_be_lost_after_publishing(client: TestClient) -> None:
    client.post("/pretend/next-publish-answer-is-lost")
    container_id = finished_container(client)
    assert publish(client, container_id).status_code == 500
    assert status_of(client, container_id) == "PUBLISHED"
    assert len(client.get("/pretend/posts").json()) == 1
    assert publish(client, finished_container(client)).status_code == 200


def test_the_next_publish_can_answer_an_unknown_error_though_the_reel_is_out(
    client: TestClient,
) -> None:
    client.post("/pretend/next-publish-answers-unknown-error")
    container_id = finished_container(client)
    reply = publish(client, container_id)
    assert (reply.status_code, reply.json()["error"]["code"]) == (400, 1)
    assert status_of(client, container_id) == "PUBLISHED"


def test_the_next_publish_can_hit_the_daily_limit_and_leave_the_reel_unpublished(
    client: TestClient,
) -> None:
    client.post("/pretend/next-publish-hits-the-daily-limit")
    container_id = finished_container(client)
    reply = publish(client, container_id)
    assert (reply.status_code, reply.json()["error"]["error_subcode"]) == (400, 2207042)
    assert status_of(client, container_id) == "FINISHED"
    assert publish(client, container_id).status_code == 200


def test_a_caption_over_2200_characters_is_refused(client: TestClient) -> None:
    reply = create_container(client, caption="x" * 2201)
    assert reply.status_code == 400
    assert reply.json()["error"]["error_subcode"] == 2207010
