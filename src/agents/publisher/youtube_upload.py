"""Send one finished video to YouTube, in the two steps YouTube asks for.

1. Send the title, description and who can see it. YouTube answers with an upload address.
2. Send the file to that address. YouTube answers with the new video's id.

Nothing is tried again by itself. A failure says in plain words what happened, and, when the file
may already have arrived, tells the owner to check the channel before posting again. The access
token and the upload address (which works like a key) are never logged.
"""

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import httpx2
from pydantic import BaseModel, ConfigDict, ValidationError

from agents.publisher.google_addresses import GoogleAddresses

logger = logging.getLogger(__name__)

PARTS_SENT = "snippet,status,paidProductPlacementDetails"
DETAILS_TIMEOUT = httpx2.Timeout(30.0)
# A slow connection may take minutes over the whole file; these are limits for one silent wait.
FILE_TIMEOUT = httpx2.Timeout(connect=30.0, read=300.0, write=120.0, pool=30.0)
YOUTUBE_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{6,20}")
LONGEST_YOUTUBE_MESSAGE = 200

CHECK_YOUR_CHANNEL = "Check your channel before posting again: the video may already be there."
NOTHING_WAS_SENT_REASON = "Couldn't reach YouTube. The video wasn't sent. Try again."
CONNECTION_LOST_REASON = f"The connection to YouTube was lost. {CHECK_YOUR_CHANNEL}"
UNCLEAR_ANSWER_REASON = f"YouTube's answer wasn't clear. {CHECK_YOUR_CHANNEL}"
DAILY_LIMIT_REASON = "YouTube's daily upload limit is reached. Try again tomorrow."
TEXT_REFUSED_REASON = "YouTube didn't accept the title or description."
FILE_UNREADABLE_REASON = "The video file couldn't be read. The video wasn't sent."
DAILY_LIMIT_ERRORS = frozenset(
    {"uploadLimitExceeded", "quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded"}
)
TEXT_REFUSED_ERRORS = frozenset({"invalidTitle", "invalidDescription"})


@dataclass(frozen=True)
class VideoToUpload:
    """Exactly what goes to YouTube."""

    video_path: Path
    title: str
    description: str  # with the credits line already under it
    privacy: Literal["public", "unlisted", "private"]
    has_ai_content: bool


@dataclass(frozen=True)
class UploadedVideo:
    youtube_video_id: str


@dataclass(frozen=True)
class UploadFailed:
    """``may_already_be_posted``: YouTube may have received the whole file all the same."""

    plain_reason: str
    may_already_be_posted: bool = False


UNCLEAR_ANSWER = UploadFailed(UNCLEAR_ANSWER_REASON, may_already_be_posted=True)


@dataclass(frozen=True)
class _UploadAddress:
    """Where the file goes. It works like a key, so it never shows when printed."""

    address: str = field(repr=False)


class _VideoReply(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str | None = None


class _ErrorDetail(BaseModel):
    model_config = ConfigDict(extra="ignore")

    reason: str = ""


class _Error(BaseModel):
    model_config = ConfigDict(extra="ignore")

    message: str = ""
    errors: list[_ErrorDetail] = []


class _ErrorReply(BaseModel):
    model_config = ConfigDict(extra="ignore")

    error: _Error = _Error()


def youtube_address_of(youtube_video_id: str) -> str:
    return f"https://www.youtube.com/shorts/{youtube_video_id}"


def upload_video(
    video: VideoToUpload,
    *,
    addresses: GoogleAddresses,
    access_token: str,
    http_client: httpx2.Client,
) -> UploadedVideo | UploadFailed:
    """Upload the video once. Gives its id on YouTube, or why it failed."""
    try:
        file_size = video.video_path.stat().st_size
    except OSError:
        return UploadFailed(FILE_UNREADABLE_REASON)
    upload_address = _send_details(video, file_size, addresses, access_token, http_client)
    if isinstance(upload_address, UploadFailed):
        return upload_address
    return _send_file(video.video_path, upload_address, access_token, http_client)


def _send_details(
    video: VideoToUpload,
    file_size: int,
    addresses: GoogleAddresses,
    access_token: str,
    http_client: httpx2.Client,
) -> _UploadAddress | UploadFailed:
    details = {
        "snippet": {"title": video.title, "description": video.description},
        "status": {
            "privacyStatus": video.privacy,
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": video.has_ai_content,
        },
        "paidProductPlacementDetails": {"hasPaidProductPlacement": False},
    }
    try:
        response = http_client.post(
            addresses.video_upload,
            params={"uploadType": "resumable", "part": PARTS_SENT},
            json=details,
            headers={
                "Authorization": f"Bearer {access_token}",
                "X-Upload-Content-Length": str(file_size),
                "X-Upload-Content-Type": "video/mp4",
            },
            timeout=DETAILS_TIMEOUT,
            follow_redirects=False,
        )
    except httpx2.TransportError:
        logger.warning("YouTube upload: no answer to the video's details")
        return UploadFailed(NOTHING_WAS_SENT_REASON)
    if response.status_code != 200:
        return _refusal(response, "details", when_unclear=UploadFailed(NOTHING_WAS_SENT_REASON))
    address = response.headers.get("location", "")
    if not _is_safe_upload_address(address, addresses):
        logger.warning("YouTube upload: the answer held no usable upload address")
        return UploadFailed(NOTHING_WAS_SENT_REASON)
    return _UploadAddress(address)


def _is_safe_upload_address(address: str, addresses: GoogleAddresses) -> bool:
    """The access token is sent there, so it must be Google itself (or the pretend Google)."""
    given, known = urlsplit(address), urlsplit(addresses.video_upload)
    if (given.scheme, given.netloc) == (known.scheme, known.netloc):
        return True
    both_are_google = all(
        (part.hostname or "").endswith(".googleapis.com") for part in (given, known)
    )
    return given.scheme == "https" and both_are_google


def _send_file(
    video_path: Path,
    upload_address: _UploadAddress,
    access_token: str,
    http_client: httpx2.Client,
) -> UploadedVideo | UploadFailed:
    try:
        with video_path.open("rb") as video_file:
            response = http_client.put(
                upload_address.address,
                content=video_file,
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "video/mp4",
                },
                timeout=FILE_TIMEOUT,
                follow_redirects=False,
            )
    except httpx2.TransportError:
        logger.warning("YouTube upload: the connection was lost while sending the file")
        return UploadFailed(CONNECTION_LOST_REASON, may_already_be_posted=True)
    except OSError:
        logger.warning("YouTube upload: the video file couldn't be read")
        return UploadFailed(FILE_UNREADABLE_REASON)
    if response.status_code not in (200, 201):
        return _refusal(response, "file", when_unclear=UNCLEAR_ANSWER)
    try:
        youtube_video_id = _VideoReply.model_validate_json(response.content).id or ""
    except ValidationError:
        youtube_video_id = ""
    if YOUTUBE_VIDEO_ID.fullmatch(youtube_video_id) is None:
        logger.warning("YouTube upload: the answer held no video id")
        return UNCLEAR_ANSWER
    return UploadedVideo(youtube_video_id)


def _refusal(
    response: httpx2.Response, step_name: str, *, when_unclear: UploadFailed
) -> UploadFailed:
    """Why YouTube said no. Only a 4xx is a clear no; anything else is ``when_unclear``."""
    try:
        error = _ErrorReply.model_validate_json(response.content).error
    except ValidationError:
        error = _Error()
    reasons = {detail.reason for detail in error.errors}
    logger.warning(
        "YouTube upload: %s refused, status=%s reasons=%s",
        step_name,
        response.status_code,
        ",".join(sorted(reasons)) or "none",
    )
    if not 400 <= response.status_code < 500:
        return when_unclear
    if reasons & DAILY_LIMIT_ERRORS:
        return UploadFailed(DAILY_LIMIT_REASON)
    if reasons & TEXT_REFUSED_ERRORS:
        return UploadFailed(TEXT_REFUSED_REASON)
    message = " ".join(error.message.split())[:LONGEST_YOUTUBE_MESSAGE]
    return UploadFailed(
        f"YouTube refused the video: {message}"
        if message
        else f"YouTube refused the video (error {response.status_code})."
    )
