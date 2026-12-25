"""Post one finished video to Instagram as a reel, in two steps the caller can keep apart.

1. ``prepare_reel_from_link`` or ``prepare_reel`` creates a container (Meta's word for a post that
   isn't out yet), lets Instagram download the video or sends it the file, and waits until it is
   processed. Nothing is public yet, so any failure here can be tried again.
2. ``publish_reel`` is the only step that makes anything public. When its answer is lost,
   ``ask_if_published`` tells whether the reel went out, so it is never posted twice.

Nothing here is sent again by itself. The access token goes only in headers; the token, the upload
address (which works like a key) and Meta's own words are never logged.
"""

import logging
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from itertools import chain, count
from pathlib import Path
from typing import Literal

import httpx2
from pydantic import BaseModel, ConfigDict, ValidationError

from agents.publisher.instagram_account import InstagramAccount
from agents.publisher.instagram_addresses import InstagramAddresses
from agents.publisher.instagram_request import (
    InstagramError,
    ask_instagram,
    is_clear_refusal,
    is_token_refused,
    read_instagram_error,
)

logger = logging.getLogger(__name__)

QUESTION_TIMEOUT = httpx2.Timeout(30.0)
# Meta answers the upload only after it has processed the whole file, so the read limit is long.
FILE_TIMEOUT = httpx2.Timeout(connect=30.0, read=600.0, write=120.0, pool=30.0)
# After the upload, Simone asks whether the reel is ready at these seconds, then once a minute,
# and a last time when the most it waits is over.
FIRST_SECONDS_TO_ASK_AT = (5, 10, 20, 30)
SECONDS_BETWEEN_LATER_QUESTIONS = 60
MOST_SECONDS_TO_WAIT_FOR_INSTAGRAM = 5 * 60
# Whether a sent file arrived can only be asked about a file: for a reel that came by link Instagram
# refuses the whole question (code 100, subcode 2207065; seen live, 2026-12-25).
STATUS_FIELDS = "status_code,status"
STATUS_FIELDS_FOR_A_SENT_FILE = f"{STATUS_FIELDS},video_status"
META_ID = re.compile(r"[0-9]+")
INSTAGRAM_WEBSITE = "https://www.instagram.com/"
LONGEST_INSTAGRAM_MESSAGE = 200

DAILY_LIMIT_CODE = 9
DAILY_LIMIT_SUBCODE = 2207042
ACCOUNT_RESTRICTED_SUBCODE = 2207050
CAPTION_TOO_LONG_SUBCODE = 2207010
UNKNOWN_CONTAINER_CODE = 100
UNKNOWN_CONTAINER_SUBCODE = 33
# Meta's "unknown error" and "temporary error": they never settle whether something happened.
UNSETTLED_ERROR_CODES = frozenset({1, 2})
# Not a real refusal: the reel can still finish after it (seen live, 2026-12-25).
PROCESSING_FAILED_TYPE = "ProcessingFailedError"

NOTHING_POSTED_TRY_AGAIN = "Nothing was posted. You can try again."
FILE_UNREADABLE_REASON = f"The video file couldn't be read. {NOTHING_POSTED_TRY_AGAIN}"
UNREACHABLE_REASON = f"Couldn't reach Instagram. {NOTHING_POSTED_TRY_AGAIN}"
UNCLEAR_ANSWER_REASON = f"Instagram's answer wasn't clear. {NOTHING_POSTED_TRY_AGAIN}"
TOOK_TOO_LONG_REASON = f"Instagram took too long to get the video ready. {NOTHING_POSTED_TRY_AGAIN}"
PROCESSING_FAILED_REASON = (
    "Instagram couldn't process the video. This is a known problem on Instagram's side, mostly "
    f"with longer videos. {NOTHING_POSTED_TRY_AGAIN}"
)
DAILY_LIMIT_REASON = (
    "Instagram's daily posting limit is reached. Nothing was posted. Try again tomorrow."
)
TOKEN_REFUSED_REASON = (
    "Instagram refused the access token. Nothing was posted. Put a new INSTAGRAM_ACCESS_TOKEN "
    "in .env and restart Simone, then try again."
)
ACCOUNT_RESTRICTED_REASON = (
    "Instagram has restricted this account. Nothing was posted. Check the account in the "
    "Instagram app, then try again."
)
CAPTION_TOO_LONG_REASON = (
    "The description is too long for Instagram. Nothing was posted. Shorten it, then try again."
)
PUBLISH_ANSWER_LOST_REASON = (
    "Instagram didn't clearly say whether the video was posted, so it may already be there. "
    "Press Post again: Simone asks Instagram first and won't post it twice."
)

PublishedState = Literal["published", "not_published", "unknown"]
PUBLISHED_STATE_BY_STATUS: dict[str, PublishedState] = {
    "PUBLISHED": "published",
    "FINISHED": "not_published",
    "ERROR": "not_published",
    "EXPIRED": "not_published",
}


@dataclass(frozen=True)
class ReelToPost:
    """Exactly what goes to Instagram."""

    video_path: Path
    caption: str  # the description with the credits line already under it
    has_ai_content: bool


@dataclass(frozen=True)
class PreparedReel:
    """A reel Instagram has ready. It is not public until ``publish_reel``."""

    container_id: str


@dataclass(frozen=True)
class PublishedReel:
    media_id: str
    address: str


@dataclass(frozen=True)
class InstagramPostFailed:
    """This try certainly made nothing public."""

    plain_reason: str


@dataclass(frozen=True)
class InstagramLostTheFile:
    """Instagram doesn't have the file, whatever else it says. Nothing is public, and sending a
    light copy usually works (seen live, 2026-12-25)."""

    plain_reason: str


@dataclass(frozen=True)
class PublishAnswerLost:
    """No answer, or one that doesn't settle it: the reel may or may not be public. Use
    ``ask_if_published`` before publishing again."""

    plain_reason: str


@dataclass(frozen=True)
class _CreatedContainer:
    """Where the file goes. The address works like a key, so it never shows when printed."""

    container_id: str
    upload_address: str = field(repr=False)


class _CreateReply(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str | None = None
    uri: str | None = None


class _UploadRefusal(BaseModel):
    model_config = ConfigDict(extra="ignore")

    type: str | None = None
    message: str | None = None


class _UploadRefusalReply(BaseModel):
    model_config = ConfigDict(extra="ignore")

    debug_info: _UploadRefusal | None = None


class _UploadingPhase(BaseModel):
    model_config = ConfigDict(extra="ignore")

    status: str | None = None


class _VideoStatus(BaseModel):
    model_config = ConfigDict(extra="ignore")

    uploading_phase: _UploadingPhase | None = None


class _StatusReply(BaseModel):
    model_config = ConfigDict(extra="ignore")

    status_code: str | None = None
    status: str | None = None
    video_status: _VideoStatus | None = None

    def says_the_file_never_arrived(self) -> bool:
        """Can be true of a reel that is FINISHED (seen live, 2026-12-25)."""
        if self.video_status is None or self.video_status.uploading_phase is None:
            return False
        return self.video_status.uploading_phase.status == "error"


class _PublishReply(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str | None = None


class _PermalinkReply(BaseModel):
    model_config = ConfigDict(extra="ignore")

    permalink: str | None = None


def instagram_profile_address(username: str) -> str:
    """The account's page: the link to show when a reel's own link isn't known."""
    return f"{INSTAGRAM_WEBSITE}{username}/"


# --- step 1: get the reel ready ------------------------------------------------------------------


def prepare_reel_from_link(
    reel: ReelToPost,
    video_link: str,
    *,
    account: InstagramAccount,
    addresses: InstagramAddresses,
    access_token: str,
    http_client: httpx2.Client,
    sleep: Callable[[float], None] = time.sleep,
) -> PreparedReel | InstagramPostFailed | InstagramLostTheFile:
    """Let Instagram download the video itself, which it can do in full HD. The link has to work
    until this returns. Makes nothing public."""
    response = _ask_for_container(
        reel, {"video_url": video_link}, account, addresses, access_token, http_client
    )
    if isinstance(response, InstagramPostFailed):
        return response
    reply = _read_create_reply(response)
    if reply is None or reply.id is None:
        logger.warning("Instagram: the answer held no usable container")
        return InstagramPostFailed(UNCLEAR_ANSWER_REASON)
    return _wait_until_ready(reply.id, STATUS_FIELDS, addresses, access_token, http_client, sleep)


def prepare_reel(
    reel: ReelToPost,
    *,
    account: InstagramAccount,
    addresses: InstagramAddresses,
    access_token: str,
    http_client: httpx2.Client,
    sleep: Callable[[float], None] = time.sleep,
) -> PreparedReel | InstagramPostFailed | InstagramLostTheFile:
    """Send the video and wait until Instagram has it ready to publish. Makes nothing public."""
    try:
        file_size = reel.video_path.stat().st_size
    except OSError:
        return InstagramPostFailed(FILE_UNREADABLE_REASON)
    container = _create_container(reel, account, addresses, access_token, http_client)
    if isinstance(container, InstagramPostFailed):
        return container
    problem = _send_file(reel.video_path, file_size, container, access_token, http_client)
    if problem is not None:
        return problem
    return _wait_until_ready(
        container.container_id,
        STATUS_FIELDS_FOR_A_SENT_FILE,
        addresses,
        access_token,
        http_client,
        sleep,
    )


def _create_container(
    reel: ReelToPost,
    account: InstagramAccount,
    addresses: InstagramAddresses,
    access_token: str,
    http_client: httpx2.Client,
) -> _CreatedContainer | InstagramPostFailed:
    """A container that waits for the file."""
    response = _ask_for_container(
        reel, {"upload_type": "resumable"}, account, addresses, access_token, http_client
    )
    if isinstance(response, InstagramPostFailed):
        return response
    container = _container_from_answer(response)
    if container is None or not _is_safe_upload_address(container.upload_address, addresses):
        logger.warning("Instagram: the answer held no usable container")
        return InstagramPostFailed(UNCLEAR_ANSWER_REASON)
    return container


def _ask_for_container(
    reel: ReelToPost,
    how_the_video_comes: dict[str, str],
    account: InstagramAccount,
    addresses: InstagramAddresses,
    access_token: str,
    http_client: httpx2.Client,
) -> httpx2.Response | InstagramPostFailed:
    """Instagram's answer, or why it made no container."""
    form = {"media_type": "REELS", **how_the_video_comes, "caption": reel.caption}
    if reel.has_ai_content:
        form["is_ai_generated"] = "true"
    response = ask_instagram(
        "creating the reel",
        "POST",
        f"{addresses.graph}/{account.account_id}/media",
        form=form,
        access_token=access_token,
        http_client=http_client,
        timeout=QUESTION_TIMEOUT,
    )
    if response is None or response.status_code >= 500:
        return InstagramPostFailed(UNREACHABLE_REASON)
    if is_clear_refusal(response):
        return _refusal(response, access_token)
    return response


def _read_create_reply(response: httpx2.Response) -> _CreateReply | None:
    if response.status_code != 200:
        return None
    try:
        reply = _CreateReply.model_validate_json(response.content)
    except ValidationError:
        return None
    return None if reply.id is None or META_ID.fullmatch(reply.id) is None else reply


def _container_from_answer(response: httpx2.Response) -> _CreatedContainer | None:
    reply = _read_create_reply(response)
    if reply is None or reply.id is None or reply.uri is None:
        return None
    return _CreatedContainer(container_id=reply.id, upload_address=reply.uri)


def _is_safe_upload_address(address: str, addresses: InstagramAddresses) -> bool:
    """The access token is sent there, so it must be Facebook itself (or the pretend Instagram)."""
    try:
        given = httpx2.URL(address)
    except httpx2.InvalidURL:
        return False
    known = httpx2.URL(addresses.file_upload)
    if (given.scheme, given.host, given.port) == (known.scheme, known.host, known.port):
        return True
    both_are_facebook = all(url.host.endswith(".facebook.com") for url in (given, known))
    return given.scheme == "https" and both_are_facebook


def _send_file(
    video_path: Path,
    file_size: int,
    container: _CreatedContainer,
    access_token: str,
    http_client: httpx2.Client,
) -> InstagramPostFailed | InstagramLostTheFile | None:
    """Stream the file from disk. Gives a problem only when Instagram clearly has no use for the
    file or never got it. ``None`` means the reel's status will tell, also after a lost answer."""
    try:
        with video_path.open("rb") as video_file:
            response = http_client.post(
                container.upload_address,
                content=video_file,  # read in small pieces; its size becomes Content-Length
                headers={
                    "Authorization": f"OAuth {access_token}",
                    "offset": "0",
                    "file_size": str(file_size),
                },
                timeout=FILE_TIMEOUT,
                follow_redirects=False,
            )
    except (httpx2.ReadTimeout, httpx2.ReadError, httpx2.RemoteProtocolError):
        logger.warning("Instagram: the answer to the file was lost; asking for the status instead")
        return None
    except httpx2.TransportError:
        logger.warning("Instagram: the file couldn't be sent")
        return InstagramPostFailed(UNREACHABLE_REASON)
    except OSError:
        logger.warning("Instagram: the video file couldn't be read")
        return InstagramPostFailed(FILE_UNREADABLE_REASON)
    return _read_upload_answer(response, access_token)


def _read_upload_answer(
    response: httpx2.Response, access_token: str
) -> InstagramPostFailed | InstagramLostTheFile | None:
    """Why the file was refused or lost, or None when it wasn't or the answer doesn't settle it.
    The upload address words its refusals in its own way (``debug_info``)."""
    if response.status_code == 200:
        return None
    details = _upload_refusal_details(response)
    logger.warning(
        "Instagram: sending the file failed, status=%s type=%s", response.status_code, details.type
    )
    if is_token_refused(response):
        return InstagramPostFailed(TOKEN_REFUSED_REASON)
    if is_clear_refusal(response):
        return _refusal(response, access_token)
    if not 400 <= response.status_code < 500 or details.type is None:
        return None
    if details.type == PROCESSING_FAILED_TYPE:
        return InstagramLostTheFile(PROCESSING_FAILED_REASON)
    return InstagramPostFailed(_refused_video_reason(details.message, access_token))


def _upload_refusal_details(response: httpx2.Response) -> _UploadRefusal:
    try:
        reply = _UploadRefusalReply.model_validate_json(response.content)
    except ValidationError:
        return _UploadRefusal()
    return reply.debug_info or _UploadRefusal()


def _waits_between_questions() -> Iterator[int]:
    """How long to wait before each question about the reel, adding up to the most Simone waits."""
    later_seconds = count(
        FIRST_SECONDS_TO_ASK_AT[-1] + SECONDS_BETWEEN_LATER_QUESTIONS,
        SECONDS_BETWEEN_LATER_QUESTIONS,
    )
    waited = 0
    for planned_second in chain(FIRST_SECONDS_TO_ASK_AT, later_seconds):
        ask_at = min(planned_second, MOST_SECONDS_TO_WAIT_FOR_INSTAGRAM)
        yield ask_at - waited
        waited = ask_at
        if waited >= MOST_SECONDS_TO_WAIT_FOR_INSTAGRAM:
            return


def _wait_until_ready(
    container_id: str,
    status_fields: str,
    addresses: InstagramAddresses,
    access_token: str,
    http_client: httpx2.Client,
    sleep: Callable[[float], None],
) -> PreparedReel | InstagramPostFailed | InstagramLostTheFile:
    """Ask now and then until Instagram has processed the video. A question that gets no clear
    answer counts as "not ready yet"."""
    for seconds in _waits_between_questions():
        sleep(seconds)
        response = _ask_for_status(
            container_id, status_fields, addresses, access_token, http_client
        )
        if response is None:
            continue
        if is_clear_refusal(response):
            return _refusal(response, access_token)
        reply = _status_from_answer(response)
        if reply.says_the_file_never_arrived():
            logger.warning("Instagram: the file never arrived, status=%s", reply.status_code)
            return InstagramLostTheFile(PROCESSING_FAILED_REASON)
        if reply.status_code == "FINISHED":
            return PreparedReel(container_id)
        if reply.status_code in ("ERROR", "EXPIRED"):
            logger.warning("Instagram: the reel ended as %s", reply.status_code)
            return InstagramPostFailed(_refused_video_reason(reply.status, access_token))
    logger.warning("Instagram: the reel wasn't ready in time")
    return InstagramPostFailed(TOOK_TOO_LONG_REASON)


# --- step 2: publish it --------------------------------------------------------------------------


def publish_reel(
    container_id: str,
    *,
    account: InstagramAccount,
    addresses: InstagramAddresses,
    access_token: str,
    http_client: httpx2.Client,
) -> PublishedReel | InstagramPostFailed | PublishAnswerLost:
    """Make a prepared reel public. Sent once. Only a refusal Simone knows is a failure: after
    anything else the reel may be out."""
    response = ask_instagram(
        "publishing the reel",
        "POST",
        f"{addresses.graph}/{account.account_id}/media_publish",
        form={"creation_id": container_id},
        access_token=access_token,
        http_client=http_client,
        timeout=QUESTION_TIMEOUT,
    )
    if response is None:
        return PublishAnswerLost(PUBLISH_ANSWER_LOST_REASON)
    refused_reason = _reason_publishing_was_refused(response)
    if refused_reason is not None:
        return InstagramPostFailed(refused_reason)
    media_id = _media_id_from_answer(response)
    if media_id is None:
        logger.warning("Instagram: the answer to publishing held no media id")
        return PublishAnswerLost(PUBLISH_ANSWER_LOST_REASON)
    link = _read_permalink(media_id, addresses, access_token, http_client)
    return PublishedReel(media_id, link or instagram_profile_address(account.username))


def _reason_publishing_was_refused(response: httpx2.Response) -> str | None:
    """Why Instagram refused, in plain words, or None when it isn't certain that it did."""
    error = read_instagram_error(response)
    if error is None or error.code in UNSETTLED_ERROR_CODES or not is_clear_refusal(response):
        return None
    return _reason_for_known_refusal(response)


def _media_id_from_answer(response: httpx2.Response) -> str | None:
    if response.status_code != 200:
        return None
    try:
        media_id = _PublishReply.model_validate_json(response.content).id or ""
    except ValidationError:
        return None
    return media_id if META_ID.fullmatch(media_id) else None


def _read_permalink(
    media_id: str,
    addresses: InstagramAddresses,
    access_token: str,
    http_client: httpx2.Client,
) -> str | None:
    """The published reel's own link, or None when it can't be read. The reel is out either way."""
    response = ask_instagram(
        "reading the reel's link",
        "GET",
        f"{addresses.graph}/{media_id}",
        query={"fields": "permalink"},
        access_token=access_token,
        http_client=http_client,
        timeout=QUESTION_TIMEOUT,
    )
    if response is None or response.status_code != 200:
        return None
    try:
        link = _PermalinkReply.model_validate_json(response.content).permalink
    except ValidationError:
        return None
    return link if link is not None and link.startswith(INSTAGRAM_WEBSITE) else None


# --- after a lost answer: did it go out? ---------------------------------------------------------


def ask_if_published(
    container_id: str,
    *,
    addresses: InstagramAddresses,
    access_token: str,
    http_client: httpx2.Client,
) -> PublishedState:
    """Whether a container's reel is public. Anything but a clear answer is "unknown", because a
    wrong "not_published" would post the video twice."""
    response = _ask_for_status(container_id, STATUS_FIELDS, addresses, access_token, http_client)
    if response is None:
        return "unknown"
    if _is_unknown_container(response):
        return "not_published"
    status_code = _status_from_answer(response).status_code
    return PUBLISHED_STATE_BY_STATUS.get(status_code or "", "unknown")


def _is_unknown_container(response: httpx2.Response) -> bool:
    error = read_instagram_error(response)
    return (
        response.status_code == 400
        and error is not None
        and error.code == UNKNOWN_CONTAINER_CODE
        and error.error_subcode == UNKNOWN_CONTAINER_SUBCODE
    )


# --- shared by the steps -------------------------------------------------------------------------


def _ask_for_status(
    container_id: str,
    status_fields: str,
    addresses: InstagramAddresses,
    access_token: str,
    http_client: httpx2.Client,
) -> httpx2.Response | None:
    return ask_instagram(
        "reading the reel's status",
        "GET",
        f"{addresses.graph}/{container_id}",
        query={"fields": status_fields},
        access_token=access_token,
        http_client=http_client,
        timeout=QUESTION_TIMEOUT,
    )


def _status_from_answer(response: httpx2.Response) -> _StatusReply:
    """The container's status, with nothing filled in when the answer isn't a clear one."""
    if response.status_code != 200:
        return _StatusReply()
    try:
        return _StatusReply.model_validate_json(response.content)
    except ValidationError:
        return _StatusReply()


def _refusal(response: httpx2.Response, access_token: str) -> InstagramPostFailed:
    """Why Instagram said no before anything was published, in plain words."""
    error = read_instagram_error(response) or InstagramError()
    return InstagramPostFailed(
        _reason_for_known_refusal(response) or _refused_video_reason(error.message, access_token)
    )


def _reason_for_known_refusal(response: httpx2.Response) -> str | None:
    """The sentence for a refusal Simone knows, or None for any other."""
    error = read_instagram_error(response) or InstagramError()
    if is_token_refused(response):
        return TOKEN_REFUSED_REASON
    if error.error_subcode == ACCOUNT_RESTRICTED_SUBCODE:
        return ACCOUNT_RESTRICTED_REASON
    if error.error_subcode == CAPTION_TOO_LONG_SUBCODE:
        return CAPTION_TOO_LONG_REASON
    if error.code == DAILY_LIMIT_CODE or error.error_subcode == DAILY_LIMIT_SUBCODE:
        return DAILY_LIMIT_REASON
    return None


def _refused_video_reason(message: str | None, access_token: str) -> str:
    """Instagram's own words, on one line and cut short. Meta can repeat a bad token in its
    message, so the token is taken out first."""
    without_token = (message or "").replace(access_token, "(token)")
    short_message = " ".join(without_token.split())[:LONGEST_INSTAGRAM_MESSAGE].rstrip(". ")
    if not short_message:
        return f"Instagram refused the video. {NOTHING_POSTED_TRY_AGAIN}"
    return f"Instagram refused the video: {short_message}. {NOTHING_POSTED_TRY_AGAIN}"
