"""The final button, "Post to @channel", from the request to the video on the pretend YouTube."""

import logging
from pathlib import Path

import httpx2
import pytest
import sqlalchemy as sa

from agents.publisher.post_to_youtube_job import STOPPED_WHILE_POSTING
from agents.publisher.postable_file_check import FILE_MOVED_SENTENCE
from agents.publisher.youtube_upload import CONNECTION_LOST_REASON
from core.api.post_routes import (
    ALREADY_POSTED_OR_POSTING,
    ANOTHER_CHANNEL_IS_CONNECTED,
    INVALID_POST_TO_YOUTUBE_REQUEST,
)
from core.db.posts_repo import record_stopped_postings, start_posting
from tests.api.test_briefs_api import wait_until
from tests.api.test_connected_accounts_api import BOARD, GoogleChoices, disconnect, log_in
from tests.api.test_post_routes_api import (
    CC_BY_CREDITS_LINE,
    PostHarness,
    ph,
    post_harness_builder,
    vertical_video_file,
)

__all__ = ["ph", "post_harness_builder", "vertical_video_file"]  # the shared fixtures


def press_post(
    ph: PostHarness, brief_id: str, *, channel_name: str = "@example_channel"
) -> httpx2.Response:
    return ph.harness.simone.post(
        f"/briefs/{brief_id}/post/post-to-youtube",
        json={
            "title": "On screen title",
            "description": "On screen text.",
            "privacy": "private",
            "channel_name": channel_name,
            "board_address": BOARD,
        },
    )


def card_of(ph: PostHarness, brief_id: str) -> dict[str, object]:
    items = ph.harness.simone.get("/briefs").json()["items"]
    card: dict[str, object] = next(item["card"] for item in items if item["id"] == brief_id)
    return card


def wait_until_posting_ends(ph: PostHarness, brief_id: str) -> None:
    def ended() -> bool:
        post = ph.post(brief_id)
        return post is not None and post.status != "posting"

    assert wait_until(ended)


def uploads(ph: PostHarness) -> list[dict[str, object]]:
    received: list[dict[str, object]] = ph.harness.pretend.get("/pretend/uploads").json()
    return received


def test_the_button_puts_the_video_on_youtube_and_the_card_gets_the_link(
    ph: PostHarness, vertical_video_file: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    brief_id = ph.ready_post(video_path=vertical_video_file)

    reply = press_post(ph, brief_id)

    assert reply.status_code == 202
    assert reply.json() == {"outcome": "posting", "login_url": None}
    wait_until_posting_ends(ph, brief_id)
    (upload,) = uploads(ph)
    assert upload["received_bytes"] == vertical_video_file.stat().st_size
    assert upload["details"] == {
        "snippet": {
            "title": "On screen title",
            "description": f"On screen text.\n\n{CC_BY_CREDITS_LINE}",
        },
        "status": {
            "privacyStatus": "private",
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": True,
        },
        "paidProductPlacementDetails": {"hasPaidProductPlacement": False},
    }
    address = f"https://www.youtube.com/shorts/{upload['id']}"
    card = card_of(ph, brief_id)
    assert (card["is_posting"], card["youtube_address"]) == (False, address)
    post = ph.get_post_reply(brief_id)
    assert (post["status"], post["youtube_address"]) == ("posted", address)
    assert "pretend-access" not in caplog.text.replace("Bearer", "")


def test_pressing_again_never_uploads_a_second_video(
    ph: PostHarness, vertical_video_file: Path
) -> None:
    brief_id = ph.ready_post(video_path=vertical_video_file)
    assert press_post(ph, brief_id).status_code == 202
    again = press_post(ph, brief_id)
    assert (again.status_code, again.json()["error"]) == (409, ALREADY_POSTED_OR_POSTING)
    wait_until_posting_ends(ph, brief_id)
    assert press_post(ph, brief_id).status_code == 409
    assert len(uploads(ph)) == 1


def test_a_lost_connection_says_why_and_the_post_can_be_posted_again(
    ph: PostHarness, vertical_video_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    brief_id = ph.ready_post(video_path=vertical_video_file)
    real_handle = ph.harness.transport.handle_request

    def drop_the_file(request: httpx2.Request) -> httpx2.Response:
        if request.method == "PUT":
            raise httpx2.WriteError("gone")
        return real_handle(request)

    with monkeypatch.context() as patched:
        patched.setattr(ph.harness.transport, "handle_request", drop_the_file)
        assert press_post(ph, brief_id).status_code == 202
        wait_until_posting_ends(ph, brief_id)
    assert card_of(ph, brief_id)["posting_failure_reason"] == CONNECTION_LOST_REASON
    assert ph.get_post_reply(brief_id)["status"] == "draft"

    assert press_post(ph, brief_id).status_code == 202
    wait_until_posting_ends(ph, brief_id)
    assert card_of(ph, brief_id)["posting_failure_reason"] is None
    assert ph.get_post_reply(brief_id)["status"] == "posted"


def test_nothing_is_sent_without_a_login_to_the_channel_on_the_button(
    ph: PostHarness, vertical_video_file: Path
) -> None:
    brief_id = ph.ready_post(video_path=vertical_video_file)
    disconnect(ph.harness)
    needs_login = press_post(ph, brief_id)
    assert needs_login.json()["outcome"] == "login_needed"
    assert needs_login.json()["login_url"]

    log_in(ph.harness, GoogleChoices(account="second"))
    other_channel = press_post(ph, brief_id)
    assert (other_channel.status_code, other_channel.json()["error"]) == (
        409,
        ANOTHER_CHANNEL_IS_CONNECTED,
    )
    assert uploads(ph) == []
    assert ph.get_post_reply(brief_id)["status"] == "draft"


def test_a_missing_file_or_an_unreadable_request_is_refused_in_plain_words(
    ph: PostHarness,
) -> None:
    brief_id = ph.ready_post()
    missing = press_post(ph, brief_id)
    assert (missing.status_code, missing.json()["error"]) == (409, FILE_MOVED_SENTENCE)
    unreadable = ph.harness.simone.post(f"/briefs/{brief_id}/post/post-to-youtube", json={})
    assert unreadable.json() == {"error": INVALID_POST_TO_YOUTUBE_REQUEST}


def test_an_upload_the_server_stopped_in_is_a_draft_again_that_says_to_check(
    ph: PostHarness,
) -> None:
    brief_id = ph.ready_post()
    session = ph.harness.session
    assert (
        start_posting(session, brief_id, title="T", description="D", privacy="private") == "started"
    )
    assert card_of(ph, brief_id)["is_posting"] is True
    assert record_stopped_postings(session, reason=STOPPED_WHILE_POSTING) == 1
    assert session.execute(sa.text("SELECT status FROM posts")).scalar_one() == "draft"
    assert card_of(ph, brief_id)["posting_failure_reason"] == STOPPED_WHILE_POSTING
