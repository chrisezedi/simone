"""The Post button, from the request to the video on the pretend YouTube and Instagram."""

import logging
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import timedelta
from pathlib import Path

import httpx2
import pytest
import sqlalchemy as sa
from sqlmodel import Session

from agents.publisher.instagram_connection import SENTENCE_FOR_NO_ACCOUNT, WhyInstagramUnavailable
from agents.publisher.instagram_upload import (
    DAILY_LIMIT_REASON,
    PROCESSING_FAILED_REASON,
    PUBLISH_ANSWER_LOST_REASON,
)
from agents.publisher.post_to_instagram_job import (
    STOPPED_BEFORE_PUBLISHING,
    STOPPED_WHILE_PUBLISHING,
)
from agents.publisher.post_to_youtube_job import (
    EARLIER_TRY_MAY_HAVE_WORKED,
    STOPPED_BEFORE_SENDING_TO_YOUTUBE,
    STOPPED_WHILE_POSTING_TO_YOUTUBE,
)
from agents.publisher.postable_file_check import FILE_MOVED_SENTENCE, WRONG_SHAPE_SENTENCE
from agents.publisher.youtube_upload import (
    CHECK_YOUR_CHANNEL,
    CONNECTION_LOST_REASON,
    NOTHING_WAS_SENT_REASON,
)
from core.api.post_text_limits import (
    ANGLE_BRACKETS_REFUSED,
    DESCRIPTION_TOO_LONG_FOR_INSTAGRAM,
    DESCRIPTION_WITH_CREDITS_TOO_LONG,
    DESCRIPTION_WITH_CREDITS_TOO_LONG_FOR_INSTAGRAM,
    TITLE_IS_EMPTY,
    TITLE_TOO_LONG,
)
from core.api.send_post import (
    CANNOT_POST_WHILE_WRITING,
    GOOGLE_REFUSES_THE_KEYS,
    GOOGLE_UNREACHABLE,
    INVALID_SEND_REQUEST,
    NO_POST_YET,
    SERVER_IS_STOPPING,
    account_changed_sentence,
    already_there_sentence,
)
from core.db.connection import session_factory
from core.db.post_deliveries_repo import save_container_before_publishing
from core.db.posts_repo import start_another_draft
from tests.api.test_briefs_api import wait_until
from tests.api.test_connected_accounts_api import (
    BOARD,
    CLIENT_SECRET,
    INSTAGRAM_TOKEN,
    ONE_DAY_LOGIN,
    PRETEND_ADDRESS,
    BrokenTransport,
    GoogleChoices,
    GoogleRefusesTransport,
    HarnessBuilder,
    RefusingTransport,
    account_now,
    come_back,
    disconnect,
    google_decides,
    log_in,
)
from tests.api.test_post_routes_api import (
    CC_BY_CREDITS_LINE,
    NO_CC_BY_CREDITS,
    FakeDraftWriter,
    PostHarness,
    PostHarnessStarter,
    finished_video_brief,
    landscape_video_file,
    ph,
    post_harness_builder,
    vertical_video_file,
)
from tests.db.test_posts_repo import finish_first_draft, make_post, start_on
from tests.pretend_instagram.pretend_server import PRETEND_ACCOUNT_ID, REFUSED_TOKEN
from tests.pretend_youtube.pretend_server import WRONG_SECRET_THE_TESTS_SEND

# The shared fixtures.
__all__ = ["landscape_video_file", "ph", "post_harness_builder", "vertical_video_file"]

NAMES = {"youtube": "@example_channel", "instagram": "@example_account"}
BOTH = ("youtube", "instagram")


def press_post(
    ph: PostHarness,
    brief_id: str,
    ticked: Sequence[str] = BOTH,
    *,
    title: str = "On screen title",
    description: str = "On screen text.",
    names: dict[str, str] = NAMES,
    board_address: str = BOARD,
) -> httpx2.Response:
    return ph.harness.simone.post(
        f"/briefs/{brief_id}/post/send",
        json={
            "title": title,
            "description": description,
            "privacy": "unlisted",
            "accounts": [
                {"platform": platform, "account_name": names[platform]} for platform in ticked
            ],
            "board_address": board_address,
        },
    )


def card_of(ph: PostHarness, brief_id: str) -> dict[str, object]:
    items = ph.harness.simone.get("/briefs").json()["items"]
    card: dict[str, object] = next(item["card"] for item in items if item["id"] == brief_id)
    return card


def deliveries(ph: PostHarness, brief_id: str) -> dict[str, str]:
    post = ph.post(brief_id)
    assert post is not None
    return {delivery.platform: delivery.status for delivery in post.deliveries}


def wait_until_posting_ends(ph: PostHarness, brief_id: str) -> None:
    assert wait_until(lambda: "posting" not in deliveries(ph, brief_id).values())


def post_and_wait(ph: PostHarness, brief_id: str, ticked: Sequence[str] = BOTH) -> None:
    reply = press_post(ph, brief_id, ticked)
    assert (reply.status_code, reply.json()) == (202, {"outcome": "posting", "login_url": None})
    wait_until_posting_ends(ph, brief_id)


def uploads(ph: PostHarness) -> list[dict[str, object]]:
    """Every video the pretend YouTube has."""
    received: list[dict[str, object]] = ph.harness.pretend.get("/pretend/uploads").json()
    return received


def reels(ph: PostHarness) -> list[dict[str, object]]:
    """Every reel that is public on the pretend Instagram."""
    published: list[dict[str, object]] = ph.harness.pretend_instagram.get("/pretend/posts").json()
    return published


def assert_nothing_happened(ph: PostHarness, brief_id: str) -> None:
    """No delivery started, nothing was sent anywhere, and the text wasn't replaced."""
    assert deliveries(ph, brief_id) == {}
    assert uploads(ph) == []
    assert not any("/media" in path or "upload" in path for path in ph.harness.instagram.paths)
    assert ph.get_post_reply(brief_id)["title"] != "On screen title"


def post_without_login(ph: PostHarness, video_path: Path) -> str:
    """A post with its draft ready while YouTube isn't connected."""
    brief_id = finished_video_brief(ph.harness.session, video_path=video_path)
    assert ph.open(brief_id).status_code == 200
    ph.wait_for_draft(brief_id)
    return brief_id


# --- posting -----------------------------------------------------------------------------------


def test_one_press_puts_the_video_on_both_and_the_card_gets_both_links(
    ph: PostHarness, vertical_video_file: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    brief_id = ph.ready_post(video_path=vertical_video_file)

    post_and_wait(ph, brief_id)

    (upload,) = uploads(ph)
    assert upload["received_bytes"] == vertical_video_file.stat().st_size
    assert upload["details"] == {
        "snippet": {
            "title": "On screen title",
            "description": f"On screen text.\n\n{CC_BY_CREDITS_LINE}",
        },
        "status": {
            "privacyStatus": "unlisted",
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": True,
        },
        "paidProductPlacementDetails": {"hasPaidProductPlacement": False},
    }
    (reel,) = reels(ph)
    assert reel["caption"] == f"On screen text.\n\n{CC_BY_CREDITS_LINE}"
    assert reel["is_ai_generated"] is True
    # The full HD video itself, not a smaller copy.
    assert reel["came_by_link"] is True
    assert reel["received_bytes"] == vertical_video_file.stat().st_size
    card = card_of(ph, brief_id)
    youtube_address = f"https://www.youtube.com/shorts/{upload['id']}"
    assert card["column"] == "published"
    assert card["deliveries"] == [
        {
            "platform": platform,
            "status": "posted",
            "address": address,
            "failure_reason": None,
        }
        for platform, address in (("youtube", youtube_address), ("instagram", reel["address"]))
    ]
    post = ph.get_post_reply(brief_id)
    assert (post["can_edit"], post["can_write_again"]) == (False, False)
    assert ph.account(brief_id, "instagram")["address"] == reel["address"]
    for secret in ("pretend-access-", CLIENT_SECRET, INSTAGRAM_TOKEN):
        assert secret not in caplog.text
        assert secret not in str(post) + str(card)


def test_the_platform_left_out_can_be_posted_to_later_and_the_first_is_never_sent_again(
    ph: PostHarness, vertical_video_file: Path
) -> None:
    brief_id = ph.ready_post(video_path=vertical_video_file)
    post_and_wait(ph, brief_id, ["youtube"])
    assert deliveries(ph, brief_id) == {"youtube": "posted"}
    assert reels(ph) == []

    refused = press_post(ph, brief_id, BOTH)
    assert (refused.status_code, refused.json()) == (
        409,
        {"error": already_there_sentence("youtube")},
    )
    assert deliveries(ph, brief_id) == {"youtube": "posted"}

    post_and_wait(ph, brief_id, ["instagram"])
    assert (len(uploads(ph)), len(reels(ph))) == (1, 1)


def test_presses_at_the_same_time_put_one_video_on_each(
    ph: PostHarness, vertical_video_file: Path
) -> None:
    brief_id = ph.ready_post(video_path=vertical_video_file)
    with ThreadPoolExecutor(max_workers=3) as pool:
        replies = list(pool.map(lambda _: press_post(ph, brief_id), range(3)))
    assert sorted(reply.status_code for reply in replies) == [202, 409, 409]
    wait_until_posting_ends(ph, brief_id)
    assert (len(uploads(ph)), len(reels(ph))) == (1, 1)


@pytest.mark.parametrize(
    "settings",
    [
        {},
        {"YOUTUBE_CLIENT_ID": "", "YOUTUBE_CLIENT_SECRET": ""},
        {"SIMONE_PRETEND_YOUTUBE_URL": ""},
    ],
)
def test_instagram_alone_needs_no_youtube_keys_or_login_and_no_title(
    post_harness_builder: PostHarnessStarter, vertical_video_file: Path, settings: dict[str, str]
) -> None:
    ph = post_harness_builder(settings, None)
    brief_id = post_without_login(ph, vertical_video_file)

    assert press_post(ph, brief_id, ["instagram"], title="").status_code == 202

    wait_until_posting_ends(ph, brief_id)
    assert len(reels(ph)) == 1
    assert ph.harness.transport.sent_addresses == []
    assert card_of(ph, brief_id)["column"] == "published"


def test_youtube_alone_works_when_this_server_may_not_talk_to_instagram(
    post_harness_builder: PostHarnessStarter, vertical_video_file: Path
) -> None:
    ph = post_harness_builder({"SIMONE_PRETEND_INSTAGRAM_URL": ""}, None)
    brief_id = ph.ready_post(video_path=vertical_video_file)
    refused = press_post(ph, brief_id)
    assert (refused.status_code, refused.json()["error"]) == (
        409,
        SENTENCE_FOR_NO_ACCOUNT[WhyInstagramUnavailable.TEST_DATABASE_NEEDS_PRETEND],
    )

    post_and_wait(ph, brief_id, ["youtube"])

    assert deliveries(ph, brief_id) == {"youtube": "posted"}
    assert ph.harness.instagram.paths == []


def test_a_landscape_video_can_go_to_instagram_but_not_to_youtube(
    ph: PostHarness, landscape_video_file: Path
) -> None:
    brief_id = ph.ready_post(video_path=landscape_video_file)
    for ticked in (BOTH, ["youtube"]):
        refused = press_post(ph, brief_id, ticked)
        assert (refused.status_code, refused.json()["error"]) == (409, WRONG_SHAPE_SENTENCE)
    assert_nothing_happened(ph, brief_id)
    post_and_wait(ph, brief_id, ["instagram"])
    assert len(reels(ph)) == 1


# --- one platform failing ----------------------------------------------------------------------


def test_when_instagram_fails_youtube_keeps_its_link_and_only_instagram_is_tried_again(
    ph: PostHarness, vertical_video_file: Path
) -> None:
    ph.harness.pretend_instagram.post("/pretend/next-three-uploads-fail")
    brief_id = ph.ready_post(video_path=vertical_video_file)

    post_and_wait(ph, brief_id)

    assert deliveries(ph, brief_id) == {"youtube": "posted", "instagram": "failed"}
    assert ph.account(brief_id, "instagram")["failure_reason"] == PROCESSING_FAILED_REASON
    assert ph.account(brief_id, "youtube")["address"]
    assert card_of(ph, brief_id)["column"] == "published"

    post_and_wait(ph, brief_id, ["instagram"])
    assert ph.account(brief_id, "instagram")["failure_reason"] is None
    assert (len(uploads(ph)), len(reels(ph))) == (1, 1)


def test_a_youtube_upload_that_may_have_arrived_is_marked_and_never_sent_with_instagrams_retry(
    ph: PostHarness, vertical_video_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ph.harness.pretend_instagram.post("/pretend/next-three-uploads-fail")
    brief_id = ph.ready_post(video_path=vertical_video_file)
    real_handle = ph.harness.transport.handle_request

    def drop_the_file(request: httpx2.Request) -> httpx2.Response:
        if request.method == "PUT":
            raise httpx2.WriteError("gone")
        return real_handle(request)

    with monkeypatch.context() as patched:
        patched.setattr(ph.harness.transport, "handle_request", drop_the_file)
        post_and_wait(ph, brief_id)
    youtube = ph.account(brief_id, "youtube")
    assert (youtube["failure_reason"], youtube["may_already_be_posted"]) == (
        CONNECTION_LOST_REASON,
        True,
    )
    assert ph.account(brief_id, "instagram")["may_already_be_posted"] is False
    started_uploads = uploads(ph)  # one, whose file never arrived

    post_and_wait(ph, brief_id, ["instagram"])

    assert ph.account(brief_id, "youtube") == youtube
    assert uploads(ph) == started_uploads
    post_and_wait(ph, brief_id, ["youtube"])  # the owner looked, and ticked it again
    assert ph.account(brief_id, "youtube")["may_already_be_posted"] is False
    assert deliveries(ph, brief_id) == {"youtube": "posted", "instagram": "posted"}


def test_a_lost_publish_answer_never_makes_a_second_reel(
    ph: PostHarness, vertical_video_file: Path
) -> None:
    ph.harness.pretend_instagram.post("/pretend/next-publish-answer-is-lost")
    brief_id = ph.ready_post(video_path=vertical_video_file)
    post_and_wait(ph, brief_id, ["instagram"])
    assert ph.account(brief_id, "instagram")["failure_reason"] == PUBLISH_ANSWER_LOST_REASON
    assert len(reels(ph)) == 1

    post_and_wait(ph, brief_id, ["instagram"])

    assert ph.account(brief_id, "instagram")["address"] == (
        "https://www.instagram.com/example_account/"
    )
    assert len(reels(ph)) == 1


def test_an_unknown_error_to_publishing_never_makes_a_second_reel(
    ph: PostHarness, vertical_video_file: Path
) -> None:
    ph.harness.pretend_instagram.post("/pretend/next-publish-answers-unknown-error")
    brief_id = ph.ready_post(video_path=vertical_video_file)
    post_and_wait(ph, brief_id, ["instagram"])
    reason = str(ph.account(brief_id, "instagram")["failure_reason"])
    assert reason == PUBLISH_ANSWER_LOST_REASON
    assert "Nothing was posted" not in reason
    assert len(reels(ph)) == 1
    unclear = ph.post(brief_id)
    assert unclear is not None
    container_id = unclear.deliveries[0].instagram_container_id
    assert container_id is not None
    ph.harness.instagram.paths.clear()

    post_and_wait(ph, brief_id, ["instagram"])

    assert deliveries(ph, brief_id) == {"instagram": "posted"}
    asked_after_the_account_check = [
        path for path in ph.harness.instagram.paths if "assigned" not in path
    ]
    assert asked_after_the_account_check == [f"/v27.0/{container_id}"]
    assert len(reels(ph)) == 1


def test_after_the_daily_limit_the_next_press_asks_first_and_makes_one_reel(
    ph: PostHarness, vertical_video_file: Path
) -> None:
    ph.harness.pretend_instagram.post("/pretend/next-publish-hits-the-daily-limit")
    brief_id = ph.ready_post(video_path=vertical_video_file)
    post_and_wait(ph, brief_id, ["instagram"])
    assert ph.account(brief_id, "instagram")["failure_reason"] == DAILY_LIMIT_REASON
    refused = ph.post(brief_id)
    assert refused is not None
    container_id = refused.deliveries[0].instagram_container_id
    assert container_id is not None
    assert reels(ph) == []
    ph.harness.instagram.paths.clear()

    post_and_wait(ph, brief_id, ["instagram"])

    asked = [path for path in ph.harness.instagram.paths if "assigned" not in path]
    assert asked[:2] == [f"/v27.0/{container_id}"] * 2
    assert deliveries(ph, brief_id) == {"instagram": "posted"}
    assert len(reels(ph)) == 1


def test_youtubes_warning_stays_through_a_clean_failure_until_a_try_ends_posted(
    ph: PostHarness, vertical_video_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    brief_id = ph.ready_post(video_path=vertical_video_file)
    real_handle = ph.harness.transport.handle_request

    def break_requests(method: str, address_part: str) -> Callable[[httpx2.Request], object]:
        def handle(request: httpx2.Request) -> httpx2.Response:
            if request.method == method and address_part in str(request.url):
                raise httpx2.WriteError("gone")
            return real_handle(request)

        return handle

    with monkeypatch.context() as patched:
        patched.setattr(ph.harness.transport, "handle_request", break_requests("PUT", ""))
        post_and_wait(ph, brief_id, ["youtube"])
    assert ph.account(brief_id, "youtube")["may_already_be_posted"] is True

    with monkeypatch.context() as patched:
        patched.setattr(
            ph.harness.transport, "handle_request", break_requests("POST", "/upload/youtube")
        )
        post_and_wait(ph, brief_id, ["youtube"])  # this time nothing was sent
    clean_failure = f"{NOTHING_WAS_SENT_REASON} {EARLIER_TRY_MAY_HAVE_WORKED}"
    youtube = ph.account(brief_id, "youtube")
    assert (youtube["failure_reason"], youtube["may_already_be_posted"]) == (clean_failure, True)
    assert CHECK_YOUR_CHANNEL in clean_failure

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(ThreadPoolExecutor, "submit", refuse_to_queue)
        assert press_post(ph, brief_id, ["youtube"]).status_code == 503
    youtube = ph.account(brief_id, "youtube")
    assert (youtube["failure_reason"], youtube["may_already_be_posted"]) == (
        f"{SERVER_IS_STOPPING} {EARLIER_TRY_MAY_HAVE_WORKED}",
        True,
    )

    post_and_wait(ph, brief_id, ["youtube"])
    youtube = ph.account(brief_id, "youtube")
    assert (youtube["delivery_status"], youtube["may_already_be_posted"]) == ("posted", False)


# --- refusals: nothing is started anywhere -----------------------------------------------------


@pytest.mark.parametrize("platform", BOTH)
def test_an_account_that_is_not_the_one_on_screen_stops_both(
    ph: PostHarness, vertical_video_file: Path, platform: str
) -> None:
    brief_id = ph.ready_post(video_path=vertical_video_file)
    refused = press_post(ph, brief_id, names={**NAMES, platform: "@someone_else"})
    expected = {
        "youtube": account_changed_sentence("youtube"),
        "instagram": account_changed_sentence("instagram"),
    }
    assert (refused.status_code, refused.json()["error"]) == (409, expected[platform])
    assert_nothing_happened(ph, brief_id)


def test_the_instagram_account_is_asked_for_anew_at_every_press(
    ph: PostHarness, vertical_video_file: Path
) -> None:
    brief_id = ph.ready_post(video_path=vertical_video_file)
    assert ph.account(brief_id, "instagram")["connection_status"] == "connected"  # now remembered

    def no_answer(path: str) -> None:
        raise httpx2.ConnectError("gone")

    ph.harness.instagram.before_request = no_answer
    refused = press_post(ph, brief_id)
    assert (refused.status_code, refused.json()["error"]) == (
        503,
        SENTENCE_FOR_NO_ACCOUNT[WhyInstagramUnavailable.UNREACHABLE],
    )
    assert_nothing_happened(ph, brief_id)


@pytest.mark.parametrize(
    ("token", "problem"),
    [
        ("", WhyInstagramUnavailable.TOKEN_MISSING),
        (REFUSED_TOKEN, WhyInstagramUnavailable.TOKEN_REFUSED),
    ],
)
def test_a_missing_or_refused_token_stops_both(
    post_harness_builder: PostHarnessStarter,
    vertical_video_file: Path,
    token: str,
    problem: WhyInstagramUnavailable,
) -> None:
    ph = post_harness_builder({"INSTAGRAM_ACCESS_TOKEN": token}, None)
    brief_id = ph.ready_post(video_path=vertical_video_file)
    refused = press_post(ph, brief_id)
    assert (refused.status_code, refused.json()["error"]) == (
        409,
        SENTENCE_FOR_NO_ACCOUNT[problem],
    )
    assert_nothing_happened(ph, brief_id)


ROOM_ON_INSTAGRAM = 2200 - len("\n\n") - len(CC_BY_CREDITS_LINE)
ROOM_ON_YOUTUBE = 5000 - len("\n\n") - len(CC_BY_CREDITS_LINE)


@pytest.mark.parametrize(
    ("ticked", "title", "description", "sentence"),
    [
        (["youtube"], " ", "Text", TITLE_IS_EMPTY),
        (BOTH, "", "Text", TITLE_IS_EMPTY),
        (["instagram"], "x" * 101, "Text", TITLE_TOO_LONG),
        (["instagram"], "", "a < b", ANGLE_BRACKETS_REFUSED),
        (
            BOTH,
            "T",
            "x" * (ROOM_ON_INSTAGRAM + 1),
            DESCRIPTION_WITH_CREDITS_TOO_LONG_FOR_INSTAGRAM,
        ),
        (["youtube"], "T", "x" * (ROOM_ON_YOUTUBE + 1), DESCRIPTION_WITH_CREDITS_TOO_LONG),
    ],
)
def test_text_that_breaks_a_ticked_platforms_limit_is_refused(
    ph: PostHarness,
    vertical_video_file: Path,
    ticked: Sequence[str],
    title: str,
    description: str,
    sentence: str,
) -> None:
    brief_id = ph.ready_post(video_path=vertical_video_file)
    refused = press_post(ph, brief_id, ticked, title=title, description=description)
    assert (refused.status_code, refused.json()) == (400, {"error": sentence})
    assert_nothing_happened(ph, brief_id)


def test_the_limits_themselves_are_allowed_and_follow_the_ticks(
    ph: PostHarness, vertical_video_file: Path
) -> None:
    brief_id = ph.ready_post(video_path=vertical_video_file)
    assert (
        press_post(ph, brief_id, ["instagram"], description="x" * ROOM_ON_INSTAGRAM).status_code
        == 202
    )
    wait_until_posting_ends(ph, brief_id)
    assert deliveries(ph, brief_id) == {"instagram": "posted"}
    assert (
        press_post(ph, brief_id, ["youtube"], description="x" * ROOM_ON_YOUTUBE).status_code == 202
    )
    wait_until_posting_ends(ph, brief_id)


def test_without_a_credits_line_the_sentence_does_not_mention_one(
    ph: PostHarness, vertical_video_file: Path
) -> None:
    brief_id = ph.ready_post(credits=NO_CC_BY_CREDITS, video_path=vertical_video_file)
    refused = press_post(ph, brief_id, description="x" * 2201)
    assert refused.json() == {"error": DESCRIPTION_TOO_LONG_FOR_INSTAGRAM}


@pytest.mark.parametrize("ticked", [["youtube"], ["instagram"], BOTH])
def test_a_missing_file_is_refused_whatever_is_ticked(
    ph: PostHarness, ticked: Sequence[str]
) -> None:
    brief_id = ph.ready_post()
    missing = press_post(ph, brief_id, ticked)
    assert (missing.status_code, missing.json()["error"]) == (409, FILE_MOVED_SENTENCE)
    assert_nothing_happened(ph, brief_id)


@pytest.mark.parametrize("ticked", [[], ["youtube", "youtube"]])
def test_no_ticks_or_a_platform_ticked_twice_is_refused_in_plain_words(
    ph: PostHarness, vertical_video_file: Path, ticked: Sequence[str]
) -> None:
    brief_id = ph.ready_post(video_path=vertical_video_file)
    refused = press_post(ph, brief_id, ticked)
    assert (refused.status_code, refused.json()) == (400, {"error": INVALID_SEND_REQUEST})
    unreadable = ph.harness.simone.post(f"/briefs/{brief_id}/post/send", json={})
    assert unreadable.json() == {"error": INVALID_SEND_REQUEST}
    assert_nothing_happened(ph, brief_id)


def test_no_post_a_draft_being_written_and_foreign_boards_are_refused(
    ph: PostHarness, vertical_video_file: Path
) -> None:
    brief_id = ph.ready_post(video_path=vertical_video_file)
    without_post = finished_video_brief(ph.harness.session, video_path=vertical_video_file)
    missing = press_post(ph, without_post)
    assert (missing.status_code, missing.json()["error"]) == (404, NO_POST_YET)
    assert press_post(ph, brief_id, board_address="http://evil.example").status_code == 400
    foreign = ph.harness.simone.post(
        f"/briefs/{brief_id}/post/send", json={}, headers={"Origin": "http://evil.example"}
    )
    assert foreign.status_code == 403
    ph.harness.session.rollback()
    start_another_draft(ph.harness.session, brief_id, replace_owner_edits=True)
    writing = press_post(ph, brief_id)
    assert (writing.status_code, writing.json()["error"]) == (409, CANNOT_POST_WHILE_WRITING)
    assert_nothing_happened(ph, brief_id)


# --- a YouTube login is needed -----------------------------------------------------------------


@pytest.mark.parametrize("ticked", [["youtube"], BOTH])
def test_without_a_login_the_reply_is_googles_address_and_nothing_is_posted_anywhere(
    ph: PostHarness, vertical_video_file: Path, ticked: Sequence[str]
) -> None:
    brief_id = post_without_login(ph, vertical_video_file)

    reply = press_post(ph, brief_id, ticked)

    body = reply.json()
    assert (reply.status_code, body["outcome"]) == (202, "login_needed")
    assert body["login_url"].startswith(f"{PRETEND_ADDRESS}/o/oauth2/v2/auth?")
    assert CLIENT_SECRET not in body["login_url"]
    assert_nothing_happened(ph, brief_id)

    back = come_back(ph.harness, google_decides(ph.harness, body["login_url"]))
    assert back.location == f"{BOARD}/?video={brief_id}&login=connected"
    assert_nothing_happened(ph, brief_id)  # logging in posts nothing

    post_and_wait(ph, brief_id, ticked)


def test_a_disconnected_or_other_channel_never_gets_the_video(
    ph: PostHarness, vertical_video_file: Path
) -> None:
    brief_id = ph.ready_post(video_path=vertical_video_file)
    disconnect(ph.harness)
    assert press_post(ph, brief_id).json()["outcome"] == "login_needed"
    log_in(ph.harness, GoogleChoices(account="second"))
    refused = press_post(ph, brief_id)
    assert refused.json()["error"] == account_changed_sentence("youtube")
    assert_nothing_happened(ph, brief_id)


def test_a_login_that_ran_out_by_the_clock_needs_a_new_one(
    ph: PostHarness, vertical_video_file: Path
) -> None:
    log_in(ph.harness, GoogleChoices(lifetime=ONE_DAY_LOGIN))
    ph.harness.now.move_forward(timedelta(days=2))
    brief_id = post_without_login(ph, vertical_video_file)
    assert press_post(ph, brief_id).json()["outcome"] == "login_needed"


def test_a_login_google_no_longer_accepts_needs_a_new_one(
    ph: PostHarness, vertical_video_file: Path
) -> None:
    brief_id = ph.ready_post(video_path=vertical_video_file)
    ph.harness.session.execute(
        sa.text("UPDATE connected_accounts SET refresh_token = 'not-a-token-google-knows'")
    )
    ph.harness.session.commit()
    assert press_post(ph, brief_id).json()["outcome"] == "login_needed"
    assert_nothing_happened(ph, brief_id)
    assert account_now(ph.harness)["state"] == "login_ran_out"


@pytest.mark.parametrize(
    ("choices", "result"),
    [
        (GoogleChoices(decision="cancel"), "cancelled"),
        (
            GoogleChoices(permissions=("https://www.googleapis.com/auth/youtube.upload",)),
            "permission_missing",
        ),
        (GoogleChoices(long_lived="no"), "no_long_lived_login"),
        (GoogleChoices(account="no_channel"), "no_channel"),
    ],
)
def test_every_login_result_returns_to_the_same_video(
    ph: PostHarness, vertical_video_file: Path, choices: GoogleChoices, result: str
) -> None:
    brief_id = post_without_login(ph, vertical_video_file)
    login_url = press_post(ph, brief_id).json()["login_url"]
    reply = come_back(ph.harness, google_decides(ph.harness, login_url, choices))
    assert (reply.status_code, reply.location) == (
        303,
        f"{BOARD}/?video={brief_id}&login={result}",
    )
    assert press_post(ph, brief_id).json()["outcome"] == "login_needed"
    assert_nothing_happened(ph, brief_id)


def test_the_way_back_is_built_from_the_stored_id_and_the_allowed_board_address_only(
    ph: PostHarness, vertical_video_file: Path
) -> None:
    brief_id = post_without_login(ph, vertical_video_file)
    login_url = press_post(ph, brief_id).json()["login_url"]
    tampered = (
        google_decides(ph.harness, login_url) + "&video=b_other&board_address=http://evil.example"
    )
    assert come_back(ph.harness, tampered).location == (
        f"{BOARD}/?video={brief_id}&login=connected"
    )


def test_a_different_channel_goes_to_the_connected_accounts_page_where_the_choice_is(
    ph: PostHarness, vertical_video_file: Path
) -> None:
    brief_id = ph.ready_post(video_path=vertical_video_file)
    ph.harness.now.move_forward(timedelta(days=8))
    login_url = press_post(ph, brief_id).json()["login_url"]
    reply = come_back(
        ph.harness, google_decides(ph.harness, login_url, GoogleChoices(account="second"))
    )
    assert reply.location == f"{BOARD}/?page=connected-accounts&login=other_channel"


def test_a_login_from_the_accounts_page_still_returns_to_the_accounts_page(
    ph: PostHarness,
) -> None:
    assert log_in(ph.harness).location == f"{BOARD}/?page=connected-accounts&login=connected"


@pytest.mark.parametrize(
    ("settings", "transport", "result"),
    [
        ({}, RefusingTransport(), "google_unreachable"),
        ({}, GoogleRefusesTransport(), "google_refused"),
        ({}, BrokenTransport(), "google_refused"),
        ({"YOUTUBE_CLIENT_SECRET": WRONG_SECRET_THE_TESTS_SEND}, None, "keys_refused"),
    ],
)
def test_a_login_that_fails_on_the_way_back_still_returns_to_the_video(
    post_harness_builder: PostHarnessStarter,
    vertical_video_file: Path,
    settings: dict[str, str],
    transport: httpx2.BaseTransport | None,
    result: str,
) -> None:
    ph = post_harness_builder(settings, transport)
    brief_id = post_without_login(ph, vertical_video_file)
    login_url = press_post(ph, brief_id).json()["login_url"]
    reply = come_back(ph.harness, google_decides(ph.harness, login_url))
    assert reply.location == f"{BOARD}/?video={brief_id}&login={result}"


@pytest.mark.parametrize(
    ("settings", "transport", "status_code", "sentence"),
    [
        ({"YOUTUBE_CLIENT_SECRET": ""}, None, 409, "YOUTUBE_CLIENT_SECRET"),
        ({"SIMONE_PRETEND_YOUTUBE_URL": ""}, None, 409, "simone_test"),
        ({}, RefusingTransport(), 503, GOOGLE_UNREACHABLE),
        ({}, BrokenTransport(), 503, GOOGLE_UNREACHABLE),
        (
            {"YOUTUBE_CLIENT_SECRET": WRONG_SECRET_THE_TESTS_SEND},
            None,
            503,
            GOOGLE_REFUSES_THE_KEYS,
        ),
    ],
)
def test_a_problem_with_google_stops_both(
    post_harness_builder: PostHarnessStarter,
    vertical_video_file: Path,
    settings: dict[str, str],
    transport: httpx2.BaseTransport | None,
    status_code: int,
    sentence: str,
) -> None:
    ph = post_harness_builder(settings, transport)
    ph.save_login_google_will_judge()
    brief_id = post_without_login(ph, vertical_video_file)
    refused = press_post(ph, brief_id)
    assert refused.status_code == status_code
    assert sentence in refused.json()["error"]
    assert_nothing_happened(ph, brief_id)


# --- a server that stops -----------------------------------------------------------------------


def refuse_to_queue(*arguments: object, **keyword_arguments: object) -> object:
    raise RuntimeError("cannot schedule new futures after shutdown")


def test_when_nothing_can_be_queued_each_platform_fails_and_can_be_tried_again(
    ph: PostHarness, vertical_video_file: Path
) -> None:
    brief_id = ph.ready_post(video_path=vertical_video_file)
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(ThreadPoolExecutor, "submit", refuse_to_queue)
        reply = press_post(ph, brief_id)
    assert (reply.status_code, reply.json()["error"]) == (503, SERVER_IS_STOPPING)
    assert deliveries(ph, brief_id) == {"youtube": "failed", "instagram": "failed"}
    for platform in BOTH:
        account = ph.account(brief_id, platform)
        assert (account["failure_reason"], account["may_already_be_posted"]) == (
            SERVER_IS_STOPPING,
            False,
        )
    post_and_wait(ph, brief_id)
    assert (len(uploads(ph)), len(reels(ph))) == (1, 1)


def test_when_only_the_second_cannot_be_queued_the_first_still_goes_out(
    ph: PostHarness, vertical_video_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    brief_id = ph.ready_post(video_path=vertical_video_file)
    monkeypatch.setattr("core.api.app._PostJobQueue.queue_instagram", lambda *_: False)
    assert press_post(ph, brief_id).status_code == 202
    wait_until_posting_ends(ph, brief_id)
    assert deliveries(ph, brief_id) == {"youtube": "posted", "instagram": "failed"}


def test_shutdown_fails_each_waiting_platform_apart_and_keeps_a_saved_container(
    migrated_engine: sa.Engine,
    test_database_url: str,
    session: Session,
    vertical_video_file: Path,
) -> None:

    gate = threading.Event()
    writer = FakeDraftWriter(session_factory(migrated_engine))
    release_soon = threading.Timer(0.5, gate.set)
    with ExitStack() as own_stack:
        builder = HarnessBuilder(migrated_engine, test_database_url, session, own_stack)
        ph = PostHarness(
            builder.start({"SIMONE_MAX_CONCURRENT_RUNS": "1"}, None, post_draft_writer=writer),
            writer,
        )
        brief_id = ph.ready_post(video_path=vertical_video_file)
        unclear_brief = post_without_login(ph, vertical_video_file)
        end_unclearly(ph, unclear_brief)
        blocking_brief = finished_video_brief(session)
        writer.gate, writer.started = gate, threading.Event()
        assert ph.open(blocking_brief).status_code == 200
        assert writer.started.wait(timeout=5)  # the only worker is busy from here on
        assert press_post(ph, brief_id).status_code == 202
        assert press_post(ph, unclear_brief, ["instagram"]).status_code == 202
        release_soon.start()
    session.rollback()
    post, unclear_post = ph.post(brief_id), ph.post(unclear_brief)
    assert post is not None and unclear_post is not None
    assert [(found.platform, found.failure_reason) for found in post.deliveries] == [
        ("youtube", STOPPED_BEFORE_SENDING_TO_YOUTUBE),
        ("instagram", STOPPED_BEFORE_PUBLISHING),
    ]
    (unclear,) = unclear_post.deliveries
    assert (unclear.failure_reason, unclear.instagram_container_id) == (
        STOPPED_WHILE_PUBLISHING,
        "555",
    )
    assert (uploads(ph), reels(ph)) == ([], [])


def end_unclearly(ph: PostHarness, brief_id: str) -> None:
    """An earlier try on Instagram whose publish answer was lost."""
    session = ph.harness.session
    session.rollback()
    earlier_try = start_on(session, brief_id, "instagram").posting_try_on("instagram")
    save_container_before_publishing(
        session,
        earlier_try,
        instagram_container_id="555",
        instagram_container_account_id=PRETEND_ACCOUNT_ID,
    )
    session.execute(sa.text("UPDATE post_deliveries SET status='failed', failure_reason='Lost'"))
    session.commit()


def test_startup_settles_what_an_earlier_server_was_posting(
    post_harness_builder: PostHarnessStarter, session: Session
) -> None:
    published_maybe, never_published = make_post(session, "one"), make_post(session, "two")
    for brief_id in (published_maybe, never_published):
        finish_first_draft(session, brief_id)
    both = start_on(session, published_maybe, "youtube", "instagram")
    start_on(session, never_published, "instagram")
    save_container_before_publishing(
        session,
        both.posting_try_on("instagram"),
        instagram_container_id="555",
        instagram_container_account_id=PRETEND_ACCOUNT_ID,
    )

    ph = post_harness_builder(None, None)

    youtube = ph.account(published_maybe, "youtube")
    assert (youtube["failure_reason"], youtube["may_already_be_posted"]) == (
        STOPPED_WHILE_POSTING_TO_YOUTUBE,
        True,
    )
    instagram = ph.account(published_maybe, "instagram")
    assert (instagram["failure_reason"], instagram["may_already_be_posted"]) == (
        STOPPED_WHILE_PUBLISHING,
        False,
    )
    post = ph.post(published_maybe)
    kept = None if post is None else post.delivery_on("instagram")
    assert kept is not None and kept.instagram_container_id == "555"
    assert ph.account(never_published, "instagram")["failure_reason"] == STOPPED_BEFORE_PUBLISHING


def test_no_database_connection_is_held_while_instagram_is_asked(
    ph: PostHarness, vertical_video_file: Path, migrated_engine: sa.Engine
) -> None:
    brief_id = ph.ready_post(video_path=vertical_video_file)
    ph.harness.session.rollback()
    open_transactions: list[int] = []

    def count_open_transactions(path: str) -> None:
        with migrated_engine.connect() as connection:
            open_transactions.append(
                connection.execute(
                    sa.text(
                        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                        "AND state = 'idle in transaction'"
                    )
                ).scalar_one()
            )

    ph.harness.instagram.before_request = count_open_transactions
    assert press_post(ph, brief_id, ["instagram"]).status_code == 202
    assert wait_until(lambda: len(reels(ph)) == 1)
    assert open_transactions and set(open_transactions) == {0}
