"""The job that puts one approved post on YouTube, and saves how it ended.

The YouTube delivery is already marked ``posting``, and the job has its own copy of the text the
owner approved. It ends ``posted`` with its YouTube id, or ``failed`` with a plain-words reason.
Nothing is tried again by itself, so one press can never make two videos. Other platforms'
deliveries are never touched.
"""

import logging
from dataclasses import dataclass, field
from pathlib import Path

import httpx2

from agents.publisher.description_to_send import description_with_credits
from agents.publisher.google_addresses import GoogleAddresses
from agents.publisher.save_posting_result import save_posted, save_posting_failure
from agents.publisher.youtube_upload import (
    CHECK_YOUR_CHANNEL,
    UploadedVideo,
    UploadFailed,
    VideoToUpload,
    upload_video,
    youtube_address_of,
)
from core.db.connection import SessionFactory
from core.db.post_deliveries_repo import DeliveryRecord
from core.db.posts_repo import PostRecord

logger = logging.getLogger(__name__)

STOPPED_BEFORE_SENDING_TO_YOUTUBE = "Simone stopped before the video was sent. Try again."
STOPPED_WHILE_POSTING_TO_YOUTUBE = f"Simone stopped while posting. {CHECK_YOUR_CHANNEL}"
WENT_WRONG_WHILE_POSTING_TO_YOUTUBE = f"Something went wrong while posting. {CHECK_YOUR_CHANNEL}"
EARLIER_TRY_MAY_HAVE_WORKED = f"An earlier try may have worked. {CHECK_YOUR_CHANNEL}"


@dataclass(frozen=True)
class YouTubePostingOrder:
    """One approved post, its video file, and the access token from the login check."""

    post: PostRecord
    video_path: Path
    addresses: GoogleAddresses
    access_token: str = field(repr=False)


def reason_with_earlier_warning(delivery: DeliveryRecord | None, reason: str) -> str:
    """The reason a try sent nothing. When an earlier try may have worked, the owner must still be
    told to check the channel."""
    if delivery is None or not delivery.may_already_be_posted:
        return reason
    end_of_sentence = "" if reason.endswith((".", "!", "?")) else "."
    return f"{reason}{end_of_sentence} {EARLIER_TRY_MAY_HAVE_WORKED}"


def post_to_youtube(
    posting_order: YouTubePostingOrder,
    *,
    session_factory: SessionFactory,
    http_client: httpx2.Client,
) -> None:
    """Upload and save the result. Never raises."""
    posting_try = posting_order.post.posting_try_on("youtube")
    result = _upload_once(posting_order, http_client)
    if isinstance(result, UploadedVideo):
        save_posted(
            session_factory,
            posting_try,
            platform_post_id=result.youtube_video_id,
            address=youtube_address_of(result.youtube_video_id),
        )
    elif result.may_already_be_posted:
        save_posting_failure(
            session_factory, posting_try, reason=result.plain_reason, may_already_be_posted=True
        )
    else:
        delivery = posting_order.post.delivery_on("youtube")
        reason = reason_with_earlier_warning(delivery, result.plain_reason)
        save_posting_failure(session_factory, posting_try, reason=reason)


def _upload_once(
    posting_order: YouTubePostingOrder, http_client: httpx2.Client
) -> UploadedVideo | UploadFailed:
    post = posting_order.post
    try:
        return upload_video(
            VideoToUpload(
                video_path=posting_order.video_path,
                title=post.title,
                description=description_with_credits(post.description, post.credits_line),
                privacy=post.privacy,
                has_ai_content=post.has_ai_content,
            ),
            addresses=posting_order.addresses,
            access_token=posting_order.access_token,
            http_client=http_client,
        )
    except Exception as error:
        # Only the kind of error is logged: its text could hold the token or the address.
        logger.error(
            "posting brief %s to YouTube ended unexpectedly (%s)",
            post.brief_id,
            type(error).__name__,
        )
        return UploadFailed(WENT_WRONG_WHILE_POSTING_TO_YOUTUBE, may_already_be_posted=True)
