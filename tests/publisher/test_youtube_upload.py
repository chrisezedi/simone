"""The two requests that send a video to YouTube, against made-up answers."""

import json
from collections.abc import Callable
from pathlib import Path

import httpx2
import pytest

from agents.publisher.google_addresses import REAL_GOOGLE_ADDRESSES
from agents.publisher.youtube_upload import (
    CONNECTION_LOST_REASON,
    DAILY_LIMIT_REASON,
    FILE_UNREADABLE_REASON,
    NOTHING_WAS_SENT_REASON,
    TEXT_REFUSED_REASON,
    UNCLEAR_ANSWER_REASON,
    UploadedVideo,
    UploadFailed,
    VideoToUpload,
    upload_video,
)

UPLOAD_ADDRESS = "https://www.googleapis.com/upload/youtube/v3/videos?upload_id=key-like"
Answer = Callable[[httpx2.Request], httpx2.Response]


def address_given(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(200, headers={"location": UPLOAD_ADDRESS})


def refused(status_code: int, reason: str) -> Answer:
    body = {"error": {"message": "Google's words", "errors": [{"reason": reason}]}}
    return lambda request: httpx2.Response(status_code, json=body)


def connection_drops(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ReadError("gone")


def upload(
    tmp_path: Path, details_answer: Answer, file_answer: Answer
) -> tuple[UploadedVideo | UploadFailed, list[httpx2.Request]]:
    video_path = tmp_path / "video.mp4"
    video_path.write_bytes(b"the whole video")
    sent: list[httpx2.Request] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        request.read()
        sent.append(request)
        return details_answer(request) if request.method == "POST" else file_answer(request)

    result = upload_video(
        VideoToUpload(video_path, "Title", "Description", "private", has_ai_content=True),
        addresses=REAL_GOOGLE_ADDRESSES,
        access_token="token-1",
        http_client=httpx2.Client(transport=httpx2.MockTransport(answer)),
    )
    return result, sent


def test_sends_the_details_then_the_whole_file_and_gives_the_video_id(tmp_path: Path) -> None:
    result, sent = upload(
        tmp_path, address_given, lambda request: httpx2.Response(200, json={"id": "abcDEF12345"})
    )

    assert result == UploadedVideo("abcDEF12345")
    details, file = sent
    assert details.url.params["uploadType"] == "resumable"
    assert json.loads(details.content) == {
        "snippet": {"title": "Title", "description": "Description"},
        "status": {
            "privacyStatus": "private",
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": True,
        },
        "paidProductPlacementDetails": {"hasPaidProductPlacement": False},
    }
    assert str(file.url) == UPLOAD_ADDRESS
    assert file.content == b"the whole video"
    assert file.headers["content-length"] == "15"
    assert details.headers["authorization"] == file.headers["authorization"] == "Bearer token-1"


@pytest.mark.parametrize(
    ("details_answer", "reason"),
    [
        (connection_drops, NOTHING_WAS_SENT_REASON),
        (refused(503, "backendError"), NOTHING_WAS_SENT_REASON),
        (refused(400, "uploadLimitExceeded"), DAILY_LIMIT_REASON),
        (refused(400, "invalidTitle"), TEXT_REFUSED_REASON),
        (refused(403, "somethingNew"), "YouTube refused the video: Google's words"),
    ],
)
def test_a_failure_before_the_file_never_sends_the_file(
    tmp_path: Path, details_answer: Answer, reason: str
) -> None:
    result, sent = upload(tmp_path, details_answer, connection_drops)
    assert result == UploadFailed(reason, may_already_be_posted=False)
    assert len(sent) == 1


@pytest.mark.parametrize("address", ["https://evil.example/upload", "http://www.googleapis.com/x"])
def test_the_token_and_file_never_go_to_an_address_that_is_not_google(
    tmp_path: Path, address: str
) -> None:
    result, sent = upload(
        tmp_path,
        lambda request: httpx2.Response(200, headers={"location": address}),
        connection_drops,
    )
    assert result == UploadFailed(NOTHING_WAS_SENT_REASON)
    assert len(sent) == 1


@pytest.mark.parametrize(
    ("file_answer", "reason"),
    [
        (connection_drops, CONNECTION_LOST_REASON),
        (refused(500, "backendError"), UNCLEAR_ANSWER_REASON),
        (lambda request: httpx2.Response(200, json={}), UNCLEAR_ANSWER_REASON),
    ],
)
def test_once_the_file_is_sent_an_unclear_end_says_to_check_the_channel(
    tmp_path: Path, file_answer: Answer, reason: str
) -> None:
    result, sent = upload(tmp_path, address_given, file_answer)
    assert result == UploadFailed(reason, may_already_be_posted=True)
    assert "Check your channel" in reason
    assert len(sent) == 2  # never tried again by itself


def test_a_missing_file_sends_nothing(tmp_path: Path) -> None:
    result = upload_video(
        VideoToUpload(tmp_path / "gone.mp4", "T", "D", "private", has_ai_content=False),
        addresses=REAL_GOOGLE_ADDRESSES,
        access_token="token-1",
        http_client=httpx2.Client(transport=httpx2.MockTransport(connection_drops)),
    )
    assert result == UploadFailed(FILE_UNREADABLE_REASON)
