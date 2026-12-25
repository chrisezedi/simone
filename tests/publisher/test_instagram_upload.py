"""Getting a reel ready, publishing it and asking about it, against made-up answers and against
the pretend Instagram."""

import logging
from collections.abc import Callable
from pathlib import Path
from urllib.parse import parse_qs

import httpx2
import pytest
from fastapi.testclient import TestClient

from agents.publisher.instagram_account import InstagramAccount, read_instagram_account
from agents.publisher.instagram_addresses import REAL_INSTAGRAM_ADDRESSES, InstagramAddresses
from agents.publisher.instagram_upload import (
    ACCOUNT_RESTRICTED_REASON,
    CAPTION_TOO_LONG_REASON,
    DAILY_LIMIT_REASON,
    DOWNLOAD_FAILED_REASON,
    MOST_SECONDS_TO_WAIT_FOR_INSTAGRAM,
    TOKEN_REFUSED_REASON,
    TOOK_TOO_LONG_REASON,
    UNCLEAR_ANSWER_REASON,
    UNREACHABLE_REASON,
    InstagramCouldNotGetTheVideo,
    InstagramPostFailed,
    PreparedReel,
    PublishAnswerLost,
    PublishedReel,
    ReelToPost,
    ask_if_published,
    prepare_reel,
    publish_reel,
)
from agents.publisher.temporary_video_link import open_link_on_this_computer
from tests.pretend_instagram.in_process_transport import PretendInstagramTransport
from tests.pretend_instagram.pretend_server import create_pretend_instagram

TOKEN = "secret-token-1"
ACCOUNT = InstagramAccount(account_id="178", username="example_account")
VIDEO = b"the whole video"
VIDEO_LINK = "https://made-up-words.trycloudflare.com/secret-path.mp4"
ALL_POLL_WAITS = [5, 5, 10, 10, 60, 60, 60, 60, 30]
Answer = Callable[[httpx2.Request], httpx2.Response]


def answers(status_code: int, body: object) -> Answer:
    return lambda request: httpx2.Response(status_code, json=body)


def refused(code: int, subcode: int | None = None, message: str = "Meta's words") -> Answer:
    return answers(400, {"error": {"message": message, "code": code, "error_subcode": subcode}})


def connection_drops(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ReadError("gone")


def status(status_code: str) -> Answer:
    return answers(200, {"status_code": status_code, "status": f"Status: {status_code}"})


container_created = answers(200, {"id": "555"})
unreadable = answers(200, ["odd"])


class MadeUpInstagram:
    """Answers each step the way the test says, and keeps every request and every wait."""

    def __init__(
        self,
        *,
        create: Answer = container_created,
        statuses: list[Answer] | None = None,
        publish: Answer = answers(200, {"id": "777"}),  # noqa: B008
        permalink: Answer = connection_drops,
    ) -> None:
        self.create, self.publish, self.permalink = create, publish, permalink
        self.statuses = statuses or [status("FINISHED")]
        self.sent: list[httpx2.Request] = []
        self.waits: list[float] = []
        self.client = httpx2.Client(transport=httpx2.MockTransport(self._reply))

    def _reply(self, request: httpx2.Request) -> httpx2.Response:
        request.read()
        self.sent.append(request)
        return self._answer_for(request)(request)

    def _answer_for(self, request: httpx2.Request) -> Answer:
        if request.url.path.endswith("/media"):
            return self.create
        if request.url.path.endswith("/media_publish"):
            return self.publish
        if "permalink" in str(request.url):
            return self.permalink
        return self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]

    def prepare(
        self, *, has_ai_content: bool = True
    ) -> PreparedReel | InstagramPostFailed | InstagramCouldNotGetTheVideo:
        return prepare_reel(
            ReelToPost(VIDEO_LINK, "Caption & credits", has_ai_content=has_ai_content),
            account=ACCOUNT,
            addresses=REAL_INSTAGRAM_ADDRESSES,
            access_token=TOKEN,
            http_client=self.client,
            sleep=self.waits.append,
        )

    def publish_container(self) -> PublishedReel | InstagramPostFailed | PublishAnswerLost:
        return publish_reel(
            "555",
            account=ACCOUNT,
            addresses=REAL_INSTAGRAM_ADDRESSES,
            access_token=TOKEN,
            http_client=self.client,
        )

    def ask(self) -> str:
        return ask_if_published(
            "555",
            addresses=REAL_INSTAGRAM_ADDRESSES,
            access_token=TOKEN,
            http_client=self.client,
        )


# --- getting the reel ready --------------------------------------------------------------------


def test_gives_instagram_the_link_and_waits_until_the_reel_is_finished() -> None:
    instagram = MadeUpInstagram(statuses=[status("IN_PROGRESS"), status("FINISHED")])

    assert instagram.prepare() == PreparedReel("555")

    create, first_status, _ = instagram.sent
    assert create.url == "https://graph.facebook.com/v27.0/178/media"
    assert parse_qs(create.content.decode()) == {
        "media_type": ["REELS"],
        "video_url": [VIDEO_LINK],
        "caption": ["Caption & credits"],
        "is_ai_generated": ["true"],
    }
    assert create.headers["authorization"] == f"Bearer {TOKEN}"
    assert first_status.url.path == "/v27.0/555"
    assert first_status.url.params["fields"] == "status_code,status"
    assert instagram.waits == [5, 5]


def test_a_video_without_ai_pictures_is_not_labelled() -> None:
    instagram = MadeUpInstagram()
    instagram.prepare(has_ai_content=False)
    assert b"is_ai_generated" not in instagram.sent[0].content


def test_gives_up_after_five_minutes_of_waiting() -> None:
    instagram = MadeUpInstagram(statuses=[status("IN_PROGRESS")])
    assert instagram.prepare() == InstagramPostFailed(TOOK_TOO_LONG_REASON)
    assert instagram.waits == ALL_POLL_WAITS
    assert sum(ALL_POLL_WAITS) == MOST_SECONDS_TO_WAIT_FOR_INSTAGRAM


@pytest.mark.parametrize("hiccup", [connection_drops, answers(500, {}), unreadable])
def test_one_status_check_without_a_clear_answer_does_not_end_the_wait(hiccup: Answer) -> None:
    instagram = MadeUpInstagram(statuses=[hiccup, status("FINISHED")])
    assert instagram.prepare() == PreparedReel("555")


@pytest.mark.parametrize("end", ["ERROR", "EXPIRED"])
def test_stops_at_once_when_instagram_did_not_get_the_video(end: str) -> None:
    instagram = MadeUpInstagram(statuses=[status(end)])
    assert instagram.prepare() == InstagramCouldNotGetTheVideo(DOWNLOAD_FAILED_REASON)
    assert instagram.waits == [5]


REFUSALS_SIMONE_KNOWS = [
    (refused(9, 2207042), DAILY_LIMIT_REASON),
    (refused(9), DAILY_LIMIT_REASON),
    (refused(190), TOKEN_REFUSED_REASON),
    (refused(25, 2207050), ACCOUNT_RESTRICTED_REASON),
    (refused(36004, 2207010), CAPTION_TOO_LONG_REASON),
]


@pytest.mark.parametrize(
    ("create", "reason"),
    [
        *REFUSALS_SIMONE_KNOWS,
        (
            refused(1, message="Something new."),
            "Instagram refused the video: Something new. Nothing was posted. You can try again.",
        ),
        (connection_drops, UNREACHABLE_REASON),
        (answers(503, {}), UNREACHABLE_REASON),
        (unreadable, UNCLEAR_ANSWER_REASON),
        (answers(200, {"id": "5/5"}), UNCLEAR_ANSWER_REASON),
    ],
)
def test_without_a_container_there_is_nothing_to_wait_for(create: Answer, reason: str) -> None:
    instagram = MadeUpInstagram(create=create)
    assert instagram.prepare() == InstagramPostFailed(reason)
    assert len(instagram.sent) == 1


def test_a_long_message_from_instagram_is_cut() -> None:
    result = MadeUpInstagram(create=refused(1, message="x" * 500)).prepare()
    assert isinstance(result, InstagramPostFailed)
    assert result.plain_reason.count("x") == 200


# --- publishing --------------------------------------------------------------------------------


def test_publishes_the_container_and_gives_its_link() -> None:
    link = "https://www.instagram.com/reel/abc/"
    instagram = MadeUpInstagram(permalink=answers(200, {"permalink": link}))
    assert instagram.publish_container() == PublishedReel("777", link)
    publish, _ = instagram.sent
    assert publish.url == "https://graph.facebook.com/v27.0/178/media_publish"
    assert publish.content == b"creation_id=555"


@pytest.mark.parametrize(
    "permalink",
    [
        connection_drops,
        answers(500, {}),
        refused(190),
        unreadable,
        answers(200, {}),
        answers(200, {"permalink": "javascript:alert(1)"}),
    ],
)
def test_a_link_that_cannot_be_read_still_counts_as_posted(permalink: Answer) -> None:
    assert MadeUpInstagram(permalink=permalink).publish_container() == PublishedReel(
        "777", "https://www.instagram.com/example_account/"
    )


@pytest.mark.parametrize(("publish", "reason"), REFUSALS_SIMONE_KNOWS)
def test_a_refusal_simone_knows_means_nothing_was_published(publish: Answer, reason: str) -> None:
    instagram = MadeUpInstagram(publish=publish)
    assert instagram.publish_container() == InstagramPostFailed(reason)


@pytest.mark.parametrize(
    "publish",
    [
        connection_drops,
        answers(500, {"error": {"message": "Oops", "code": 2}}),
        refused(1),  # Meta's "unknown error"
        refused(2),  # Meta's "temporary error"
        refused(1, 2207042),  # not settled by a subcode either
        refused(9007),  # "already published"
        refused(100, 33),
        refused(12345, message="Something new."),
        answers(302, {}),
        answers(400, ["odd"]),
        answers(200, {}),
        unreadable,
    ],
)
def test_any_other_answer_to_publishing_is_lost_and_never_sent_again(publish: Answer) -> None:
    instagram = MadeUpInstagram(publish=publish)
    result = instagram.publish_container()
    assert isinstance(result, PublishAnswerLost)
    assert "Nothing was posted" not in result.plain_reason
    assert len(instagram.sent) == 1


# --- asking whether it was published -----------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (status("PUBLISHED"), "published"),
        (status("FINISHED"), "not_published"),
        (status("ERROR"), "not_published"),
        (status("EXPIRED"), "not_published"),
        (refused(100, 33), "not_published"),
        (status("IN_PROGRESS"), "unknown"),
        (status("SOMETHING_NEW"), "unknown"),
        (refused(100), "unknown"),
        (refused(190), "unknown"),
        (answers(500, {"error": {"code": 100, "error_subcode": 33}}), "unknown"),
        (unreadable, "unknown"),
        (connection_drops, "unknown"),
    ],
)
def test_only_a_clear_answer_says_whether_it_was_published(answer: Answer, expected: str) -> None:
    assert MadeUpInstagram(statuses=[answer]).ask() == expected


# --- the token ---------------------------------------------------------------------------------


def test_the_token_never_shows_in_an_address_a_log_line_or_a_result(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    leaking = refused(1, message=f"Malformed access token {TOKEN}")
    leaking_status = answers(200, {"status_code": "ERROR", "status": f"Bad {TOKEN}"})
    for instagram in (
        MadeUpInstagram(),
        MadeUpInstagram(create=leaking),
        MadeUpInstagram(statuses=[leaking_status]),
        MadeUpInstagram(statuses=[leaking]),
        MadeUpInstagram(publish=leaking),
    ):
        results = (instagram.prepare(), instagram.publish_container(), instagram.ask())
        assert TOKEN not in repr(results)
        assert VIDEO_LINK not in repr(ReelToPost(VIDEO_LINK, "Caption", has_ai_content=True))
        assert all(TOKEN not in str(request.url) for request in instagram.sent)
    assert TOKEN not in caplog.text


# --- against the pretend Instagram -------------------------------------------------------------

PRETEND_ADDRESSES = InstagramAddresses(graph="http://127.0.0.1:8003/v27.0")


def test_the_whole_journey_works_against_the_pretend_instagram(tmp_path: Path) -> None:
    video_path = tmp_path / "video.mp4"
    video_path.write_bytes(VIDEO)
    pretend = TestClient(create_pretend_instagram())
    http_client = httpx2.Client(transport=PretendInstagramTransport(pretend))
    account = read_instagram_account(PRETEND_ADDRESSES, access_token=TOKEN, http_client=http_client)
    assert isinstance(account, InstagramAccount)

    with open_link_on_this_computer(video_path) as video_link:
        assert video_link is not None
        prepared = prepare_reel(
            ReelToPost(video_link, "Caption é", has_ai_content=True),
            account=account,
            addresses=PRETEND_ADDRESSES,
            access_token=TOKEN,
            http_client=http_client,
            sleep=lambda seconds: None,
        )
    assert isinstance(prepared, PreparedReel)

    def ask() -> str:
        return ask_if_published(
            prepared.container_id,
            addresses=PRETEND_ADDRESSES,
            access_token=TOKEN,
            http_client=http_client,
        )

    assert ask() == "not_published"
    published = publish_reel(
        prepared.container_id,
        account=account,
        addresses=PRETEND_ADDRESSES,
        access_token=TOKEN,
        http_client=http_client,
    )
    assert isinstance(published, PublishedReel)
    assert ask() == "published"
    assert pretend.get("/pretend/posts").json() == [
        {
            "caption": "Caption é",
            "is_ai_generated": True,
            "received_bytes": len(VIDEO),
            "address": published.address,
        }
    ]
