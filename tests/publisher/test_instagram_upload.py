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
    FILE_UNREADABLE_REASON,
    MOST_SECONDS_TO_WAIT_FOR_INSTAGRAM,
    PROCESSING_FAILED_REASON,
    TOKEN_REFUSED_REASON,
    TOOK_TOO_LONG_REASON,
    UNCLEAR_ANSWER_REASON,
    UNREACHABLE_REASON,
    InstagramLostTheFile,
    InstagramPostFailed,
    PreparedReel,
    PublishAnswerLost,
    PublishedReel,
    ReelToPost,
    ask_if_published,
    prepare_reel,
    publish_reel,
)
from tests.pretend_instagram.in_process_transport import PretendInstagramTransport
from tests.pretend_instagram.pretend_server import create_pretend_instagram

TOKEN = "secret-token-1"
ACCOUNT = InstagramAccount(account_id="178", username="example_account")
UPLOAD_ADDRESS = "https://rupload.facebook.com/ig-api-upload/v27.0/555?key=KEY"
VIDEO = b"the whole video"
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


container_created = answers(200, {"id": "555", "uri": UPLOAD_ADDRESS})
file_received = answers(200, {"success": True})
unreadable = answers(200, ["odd"])


class MadeUpInstagram:
    """Answers each step the way the test says, and keeps every request and every wait."""

    def __init__(
        self,
        *,
        create: Answer = container_created,
        file: Answer = file_received,
        statuses: list[Answer] | None = None,
        publish: Answer = answers(200, {"id": "777"}),  # noqa: B008
        permalink: Answer = connection_drops,
    ) -> None:
        self.create, self.file, self.publish, self.permalink = create, file, publish, permalink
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
        if request.url.host == "rupload.facebook.com":
            return self.file
        if "permalink" in str(request.url):
            return self.permalink
        return self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]

    def prepare(
        self, video_path: Path, *, has_ai_content: bool = True
    ) -> PreparedReel | InstagramPostFailed | InstagramLostTheFile:
        return prepare_reel(
            ReelToPost(video_path, "Caption & credits", has_ai_content=has_ai_content),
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


@pytest.fixture
def video_path(tmp_path: Path) -> Path:
    path = tmp_path / "video.mp4"
    path.write_bytes(VIDEO)
    return path


# --- getting the reel ready --------------------------------------------------------------------


def test_creates_the_reel_sends_the_file_and_waits_until_it_is_finished(video_path: Path) -> None:
    instagram = MadeUpInstagram(statuses=[status("IN_PROGRESS"), status("FINISHED")])

    assert instagram.prepare(video_path) == PreparedReel("555")

    create, file, first_status, _ = instagram.sent
    assert create.url == "https://graph.facebook.com/v27.0/178/media"
    assert parse_qs(create.content.decode()) == {
        "media_type": ["REELS"],
        "upload_type": ["resumable"],
        "caption": ["Caption & credits"],
        "is_ai_generated": ["true"],
    }
    assert create.headers["authorization"] == f"Bearer {TOKEN}"
    assert str(file.url) == UPLOAD_ADDRESS
    assert file.headers["authorization"] == f"OAuth {TOKEN}"
    assert file.headers["offset"] == "0"
    assert file.headers["file_size"] == file.headers["content-length"] == str(len(VIDEO))
    assert "transfer-encoding" not in file.headers
    assert file.content == VIDEO
    assert file.extensions["timeout"]["read"] == 600.0
    assert file.extensions["timeout"]["write"] == 120.0
    assert first_status.url.path == "/v27.0/555"
    assert instagram.waits == [5, 5]


def test_a_video_without_ai_pictures_is_not_labelled(video_path: Path) -> None:
    instagram = MadeUpInstagram()
    instagram.prepare(video_path, has_ai_content=False)
    assert b"is_ai_generated" not in instagram.sent[0].content


def test_gives_up_after_five_minutes_of_waiting(video_path: Path) -> None:
    instagram = MadeUpInstagram(statuses=[status("IN_PROGRESS")])
    assert instagram.prepare(video_path) == InstagramPostFailed(TOOK_TOO_LONG_REASON)
    assert instagram.waits == ALL_POLL_WAITS
    assert sum(ALL_POLL_WAITS) == MOST_SECONDS_TO_WAIT_FOR_INSTAGRAM


@pytest.mark.parametrize("hiccup", [connection_drops, answers(500, {}), unreadable])
def test_one_status_check_without_a_clear_answer_does_not_end_the_wait(
    video_path: Path, hiccup: Answer
) -> None:
    instagram = MadeUpInstagram(statuses=[hiccup, status("FINISHED")])
    assert instagram.prepare(video_path) == PreparedReel("555")


@pytest.mark.parametrize("end", ["ERROR", "EXPIRED"])
def test_stops_at_once_when_instagram_cannot_use_the_video(video_path: Path, end: str) -> None:
    instagram = MadeUpInstagram(statuses=[status(end)])
    result = instagram.prepare(video_path)
    assert isinstance(result, InstagramPostFailed)
    assert f"Status: {end}" in result.plain_reason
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
        (answers(200, {"id": "555"}), UNCLEAR_ANSWER_REASON),
        (answers(200, {"id": "5/5", "uri": UPLOAD_ADDRESS}), UNCLEAR_ANSWER_REASON),
    ],
)
def test_a_failure_before_the_file_never_sends_the_file(
    video_path: Path, create: Answer, reason: str
) -> None:
    instagram = MadeUpInstagram(create=create)
    assert instagram.prepare(video_path) == InstagramPostFailed(reason)
    assert len(instagram.sent) == 1


@pytest.mark.parametrize(
    "address",
    [
        "https://evil.example/upload",
        "http://rupload.facebook.com/x",
        "https://notfacebook.com/x",
        "https://facebook.com.evil.example/x",
        "https://rupload.facebook.com@evil.example/x",
        "https://[broken",
        "",
    ],
)
def test_the_token_never_goes_to_an_address_that_is_not_facebook(
    video_path: Path, address: str
) -> None:
    instagram = MadeUpInstagram(create=answers(200, {"id": "555", "uri": address}))
    assert instagram.prepare(video_path) == InstagramPostFailed(UNCLEAR_ANSWER_REASON)
    assert len(instagram.sent) == 1


def upload_refused(status_code: int, message: str, error_type: str = "OtherError") -> Answer:
    details = {"retriable": False, "type": error_type, "message": message}
    return answers(status_code, {"debug_info": details})


def read_times_out(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ReadTimeout("slow")


def cannot_connect(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ConnectError("no connection")


processing_failed = upload_refused(400, "Request processing failed", "ProcessingFailedError")


@pytest.mark.parametrize(
    ("file", "reason"),
    [
        (cannot_connect, UNREACHABLE_REASON),
        (refused(190), TOKEN_REFUSED_REASON),
        (upload_refused(401, "Bad token"), TOKEN_REFUSED_REASON),
        (
            upload_refused(400, "Wrong  format"),
            "Instagram refused the video: Wrong format. Nothing was posted. You can try again.",
        ),
    ],
)
def test_a_file_that_is_clearly_refused_or_never_sent_ends_it_without_waiting(
    video_path: Path, file: Answer, reason: str
) -> None:
    instagram = MadeUpInstagram(file=file)
    assert instagram.prepare(video_path) == InstagramPostFailed(reason)
    assert "Nothing was posted" in reason
    assert instagram.waits == []


UNCLEAR_FILE_ANSWERS = [
    connection_drops,
    read_times_out,
    answers(500, {}),
    unreadable,
]


@pytest.mark.parametrize("file", UNCLEAR_FILE_ANSWERS)
def test_after_an_unclear_answer_to_the_file_a_finished_status_means_ready(
    video_path: Path, file: Answer
) -> None:
    instagram = MadeUpInstagram(file=file, statuses=[status("IN_PROGRESS"), status("FINISHED")])
    assert instagram.prepare(video_path) == PreparedReel("555")
    assert [request.url.host for request in instagram.sent].count("rupload.facebook.com") == 1


def test_after_processing_failed_the_file_is_lost_and_simone_does_not_wait(
    video_path: Path,
) -> None:
    instagram = MadeUpInstagram(file=processing_failed, statuses=[status("FINISHED")])
    assert instagram.prepare(video_path) == InstagramLostTheFile(PROCESSING_FAILED_REASON)
    assert instagram.waits == []


@pytest.mark.parametrize("status_code", ["FINISHED", "IN_PROGRESS", "ERROR"])
@pytest.mark.parametrize("file", [file_received, connection_drops])
def test_a_reel_whose_file_never_arrived_is_not_ready_whatever_its_status(
    video_path: Path, file: Answer, status_code: str
) -> None:
    """Seen live, 2026-12-25: FINISHED, with 0 bytes received."""
    without_file = answers(
        200, {"status_code": status_code, "video_status": {"uploading_phase": {"status": "error"}}}
    )
    instagram = MadeUpInstagram(file=file, statuses=[without_file])
    assert instagram.prepare(video_path) == InstagramLostTheFile(PROCESSING_FAILED_REASON)
    assert instagram.waits == [5]


@pytest.mark.parametrize("file", UNCLEAR_FILE_ANSWERS)
def test_after_an_unclear_answer_to_the_file_the_wait_is_the_usual_one(
    video_path: Path, file: Answer
) -> None:
    instagram = MadeUpInstagram(file=file, statuses=[status("IN_PROGRESS")])
    assert instagram.prepare(video_path) == InstagramPostFailed(TOOK_TOO_LONG_REASON)
    assert instagram.waits == ALL_POLL_WAITS


def test_a_long_message_from_instagram_is_cut(video_path: Path) -> None:
    result = MadeUpInstagram(create=refused(1, message="x" * 500)).prepare(video_path)
    assert isinstance(result, InstagramPostFailed)
    assert result.plain_reason.count("x") == 200


def test_a_missing_file_sends_nothing(tmp_path: Path) -> None:
    instagram = MadeUpInstagram()
    result = instagram.prepare(tmp_path / "gone.mp4")
    assert result == InstagramPostFailed(FILE_UNREADABLE_REASON)
    assert instagram.sent == []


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
    video_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    leaking = refused(1, message=f"Malformed access token {TOKEN}")
    leaking_file = upload_refused(400, f"Malformed access token {TOKEN}")
    leaking_status = answers(200, {"status_code": "ERROR", "status": f"Bad {TOKEN}"})
    for instagram in (
        MadeUpInstagram(),
        MadeUpInstagram(create=leaking),
        MadeUpInstagram(file=leaking_file),
        MadeUpInstagram(statuses=[leaking_status]),
        MadeUpInstagram(statuses=[leaking]),
        MadeUpInstagram(publish=leaking),
    ):
        results = (instagram.prepare(video_path), instagram.publish_container(), instagram.ask())
        assert TOKEN not in repr(results)
        assert all(TOKEN not in str(request.url) for request in instagram.sent)
    assert TOKEN not in caplog.text


# --- against the pretend Instagram -------------------------------------------------------------

PRETEND_ADDRESSES = InstagramAddresses(
    graph="http://127.0.0.1:8003/v27.0", file_upload="http://127.0.0.1:8003/ig-api-upload/v27.0"
)


def test_the_whole_journey_works_against_the_pretend_instagram(video_path: Path) -> None:
    pretend = TestClient(create_pretend_instagram())
    http_client = httpx2.Client(transport=PretendInstagramTransport(pretend))
    account = read_instagram_account(PRETEND_ADDRESSES, access_token=TOKEN, http_client=http_client)
    assert isinstance(account, InstagramAccount)

    prepared = prepare_reel(
        ReelToPost(video_path, "Caption é", has_ai_content=True),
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
            "came_by_link": False,
            "address": published.address,
        }
    ]


def test_with_the_pretend_instagram_the_file_never_goes_to_the_real_one(video_path: Path) -> None:
    instagram = MadeUpInstagram()
    result = prepare_reel(
        ReelToPost(video_path, "Caption", has_ai_content=False),
        account=ACCOUNT,
        addresses=PRETEND_ADDRESSES,
        access_token=TOKEN,
        http_client=instagram.client,
        sleep=instagram.waits.append,
    )
    assert result == InstagramPostFailed(UNCLEAR_ANSWER_REASON)
    assert len(instagram.sent) == 1
