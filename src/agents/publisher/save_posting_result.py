"""Save how one try to post ended, on that platform's delivery only. Nothing here raises.

A video that is out but couldn't be saved as posted is logged as an error with its id, because
from then on only the log knows.
"""

import logging

from core.db.connection import SessionFactory
from core.db.post_deliveries_repo import PostingTry, record_posted, record_posting_failure

logger = logging.getLogger(__name__)


def save_posted(
    session_factory: SessionFactory,
    posting_try: PostingTry,
    *,
    platform_post_id: str | None,
    address: str,
) -> None:
    """The video is on the platform."""
    try:
        with session_factory() as session:
            was_saved = record_posted(
                session, posting_try, platform_post_id=platform_post_id, address=address
            )
    except Exception:
        logger.exception("saving a posted video failed")
        was_saved = False
    if not was_saved:
        logger.error(
            "the video of brief %s IS on %s (id %s, %s) but that couldn't be saved",
            posting_try.brief_id,
            posting_try.platform,
            platform_post_id,
            address,
        )


def save_posting_failure(
    session_factory: SessionFactory,
    posting_try: PostingTry,
    *,
    reason: str,
    may_already_be_posted: bool = False,
) -> None:
    """The try failed, with the reason in plain words (see ``record_posting_failure``)."""
    try:
        with session_factory() as session:
            was_saved = record_posting_failure(
                session, posting_try, reason=reason, may_already_be_posted=may_already_be_posted
            )
    except Exception:
        logger.exception("saving a failed post failed")
        was_saved = False
    if not was_saved:
        logger.error(
            "could not save why posting brief %s to %s failed: %s",
            posting_try.brief_id,
            posting_try.platform,
            reason,
        )
