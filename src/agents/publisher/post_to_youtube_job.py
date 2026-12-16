"""The job behind "Post to @channel": upload one approved post, and save how it ended.

The post is already marked ``posting``, with exactly the text the owner approved. It ends
``posted`` with its YouTube id, or as a draft again with a plain-words reason. Nothing is tried
again by itself, so one press can never make two videos.
"""

import logging
from dataclasses import dataclass, field
from pathlib import Path

import httpx2

from agents.publisher.google_addresses import GoogleAddresses
from agents.publisher.post_draft_clean_up import BLANK_LINE_BEFORE_CREDITS
from agents.publisher.youtube_upload import (
    CHECK_YOUR_CHANNEL,
    UploadedVideo,
    UploadFailed,
    VideoToUpload,
    upload_video,
)
from core.db.connection import SessionFactory
from core.db.posts_repo import PostRecord, record_posted, record_posting_failure

logger = logging.getLogger(__name__)

STOPPED_BEFORE_POSTING = "Simone stopped before the video was sent. Nothing was posted."
STOPPED_WHILE_POSTING = f"Simone stopped while posting. {CHECK_YOUR_CHANNEL}"
WENT_WRONG_WHILE_POSTING = f"Something went wrong while posting. {CHECK_YOUR_CHANNEL}"


@dataclass(frozen=True)
class PostToUpload:
    """One approved post, its video file, and the access token from the login check."""

    post: PostRecord
    video_path: Path
    addresses: GoogleAddresses
    access_token: str = field(repr=False)


def description_with_credits(post: PostRecord) -> str:
    """The description as YouTube gets it: the credits line under it when there is one."""
    if not post.credits_line:
        return post.description
    if not post.description:
        return post.credits_line
    return f"{post.description}{BLANK_LINE_BEFORE_CREDITS}{post.credits_line}"


def post_to_youtube(
    to_upload: PostToUpload, *, session_factory: SessionFactory, http_client: httpx2.Client
) -> None:
    """Upload and save the result. Never raises."""
    post = to_upload.post
    try:
        result = upload_video(
            VideoToUpload(
                video_path=to_upload.video_path,
                title=post.title,
                description=description_with_credits(post),
                privacy=post.privacy,
                has_ai_content=post.has_ai_content,
            ),
            addresses=to_upload.addresses,
            access_token=to_upload.access_token,
            http_client=http_client,
        )
    except Exception as error:
        # Only the kind of error is logged: its text could hold the token or the address.
        logger.error(
            "posting brief %s ended unexpectedly (%s)", post.brief_id, type(error).__name__
        )
        result = UploadFailed(WENT_WRONG_WHILE_POSTING)
    try:
        _save_result(post.brief_id, result, session_factory)
    except Exception:
        logger.exception("could not save how posting brief %s ended: %s", post.brief_id, result)


def _save_result(
    brief_id: str, result: UploadedVideo | UploadFailed, session_factory: SessionFactory
) -> None:
    with session_factory() as session:
        if isinstance(result, UploadedVideo):
            record_posted(session, brief_id, youtube_video_id=result.youtube_video_id)
        else:
            record_posting_failure(session, brief_id, reason=result.plain_reason)
