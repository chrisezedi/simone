"""Persistence for post deliveries: how sending one post to one platform is going, or went.

A delivery's life: ``posting`` -> ``posted``, or ``failed`` with a plain-words reason. Only
``posts_repo.start_posting`` makes one ``posting``, with the post's row locked, and only from
nothing or ``failed``; so a platform that has the video, or is getting it, is never sent it again.

Every result names its try (``PostingTry``: the brief, the platform and the moment that try
started) and changes only that delivery. A late result of an older try changes nothing.

``instagram_container_id`` is Instagram's memory of a publish that was tried. It is saved just
before publishing, and only ``forget_container`` takes it away, once Instagram has said the
container isn't published. A failed try, starting again, a stopped server and a job that never ran
all leave it alone, so the next try asks Instagram first.

``may_already_be_posted`` is the same memory for YouTube, which can't be asked. Once a try may have
worked it stays, through every later try, until one ends ``posted``.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlmodel import Session, col, update

from core.db.models import PostDeliveryRow, PostRow, VideoRow

__all__ = [
    "PLATFORMS_IN_ORDER",
    "DeliveryRecord",
    "DeliveryStatus",
    "PostPlatform",
    "PostingTry",
    "forget_container",
    "is_being_posted",
    "is_posted_anywhere",
    "is_posted_everywhere",
    "list_deliveries_of_briefs",
    "mark_platforms_posting_without_commit",
    "read_deliveries_of_brief",
    "record_posted",
    "record_posting_failure",
    "record_stopped_postings",
    "save_container_before_publishing",
]

PostPlatform = Literal["youtube", "instagram"]
DeliveryStatus = Literal["posting", "posted", "failed"]

# Every platform Simone posts to, in the order the board shows them (the database enum's order).
PLATFORMS_IN_ORDER: tuple[PostPlatform, ...] = ("youtube", "instagram")

_PLATFORM_BY_NAME: dict[str, PostPlatform] = {"youtube": "youtube", "instagram": "instagram"}
_STATUS_BY_NAME: dict[str, DeliveryStatus] = {
    "posting": "posting",
    "posted": "posted",
    "failed": "failed",
}


@dataclass(frozen=True)
class PostingTry:
    """One try to put a brief's video on one platform. ``started_at`` tells it from a later try."""

    brief_id: str
    platform: PostPlatform
    started_at: datetime


@dataclass(frozen=True)
class DeliveryRecord:
    """One post on one platform, as stored."""

    platform: PostPlatform
    status: DeliveryStatus
    platform_post_id: str | None  # None on a posted reel whose publish answer was lost
    address: str | None  # once posted
    instagram_container_id: str | None  # set: ask Instagram about it before posting again
    instagram_container_account_id: str | None  # the Instagram account the container belongs to
    failure_reason: str | None  # plain words, when failed
    may_already_be_posted: bool  # a try may have worked and Simone can't find out (YouTube)
    started_at: datetime
    posted_at: datetime | None


def _record_from_row(row: PostDeliveryRow) -> DeliveryRecord:
    # The database enums allow only the names looked up here.
    return DeliveryRecord(
        platform=_PLATFORM_BY_NAME[row.platform],
        status=_STATUS_BY_NAME[row.status],
        platform_post_id=row.platform_post_id,
        address=row.address,
        instagram_container_id=row.instagram_container_id,
        instagram_container_account_id=row.instagram_container_account_id,
        failure_reason=row.failure_reason,
        may_already_be_posted=row.may_already_be_posted,
        started_at=row.started_at,
        posted_at=row.posted_at,
    )


# --- what a post's deliveries say together ---------------------------------------------------


def is_being_posted(deliveries: Sequence[DeliveryRecord]) -> bool:
    return any(delivery.status == "posting" for delivery in deliveries)


def is_posted_anywhere(deliveries: Sequence[DeliveryRecord]) -> bool:
    return any(delivery.status == "posted" for delivery in deliveries)


def is_posted_everywhere(deliveries: Sequence[DeliveryRecord]) -> bool:
    posted_platforms = {delivery.platform for delivery in deliveries if delivery.status == "posted"}
    return posted_platforms == set(PLATFORMS_IN_ORDER)


# --- reading ---------------------------------------------------------------------------------


def list_deliveries_of_briefs(
    session: Session, brief_ids: Sequence[str]
) -> dict[str, tuple[DeliveryRecord, ...]]:
    """The deliveries of each brief's post, in the board's platform order. Read apart from the
    briefs themselves, so a video on two platforms never shows as two cards. Briefs with none
    are left out."""
    rows = session.execute(
        sa.select(col(VideoRow.brief_id), PostDeliveryRow)
        .join(PostRow, col(PostRow.video_id) == col(VideoRow.id))
        .join(PostDeliveryRow, col(PostDeliveryRow.post_id) == col(PostRow.id))
        .where(col(VideoRow.brief_id).in_(brief_ids))
        .order_by(col(PostDeliveryRow.platform))
        .execution_options(populate_existing=True)
    ).all()
    deliveries_by_brief: dict[str, tuple[DeliveryRecord, ...]] = {}
    for brief_id, row in rows:
        earlier_ones = deliveries_by_brief.get(brief_id, ())
        deliveries_by_brief[brief_id] = (*earlier_ones, _record_from_row(row))
    return deliveries_by_brief


def read_deliveries_of_brief(session: Session, brief_id: str) -> tuple[DeliveryRecord, ...]:
    """The deliveries of one brief's post; empty when it was never sent anywhere."""
    return list_deliveries_of_briefs(session, [brief_id]).get(brief_id, ())


# --- starting a try --------------------------------------------------------------------------


def mark_platforms_posting_without_commit(
    session: Session, post_id: int, platforms: Sequence[PostPlatform]
) -> None:
    """Start a new try on each platform. The caller holds the lock on the post's row, has checked
    that none of them is ``posting`` or ``posted``, and commits. What earlier tries left to
    remember stays: ``instagram_container_id`` and ``may_already_be_posted``."""
    new_try = {
        "status": "posting",
        "failure_reason": None,
        "started_at": sa.func.now(),
        "updated_at": sa.func.now(),
    }
    for platform in platforms:
        session.execute(
            postgres_insert(PostDeliveryRow)
            .values(post_id=post_id, platform=platform, **new_try)
            .on_conflict_do_update(constraint="uq_post_deliveries_post_id_platform", set_=new_try)
        )


# --- how a try goes --------------------------------------------------------------------------


def _change_running_try(
    session: Session, posting_try: PostingTry, values: dict[str, object]
) -> bool:
    """Change one delivery and commit, only while that very try is still ``posting``. ``False``
    when it isn't, in which case nothing changed."""
    post_id = (
        sa.select(col(PostRow.id))
        .join(VideoRow, col(PostRow.video_id) == col(VideoRow.id))
        .where(col(VideoRow.brief_id) == posting_try.brief_id)
        .scalar_subquery()
    )
    statement = (
        update(PostDeliveryRow)
        .where(
            col(PostDeliveryRow.post_id) == post_id,
            col(PostDeliveryRow.platform) == posting_try.platform,
            col(PostDeliveryRow.status) == "posting",
            col(PostDeliveryRow.started_at) == posting_try.started_at,
        )
        .values(**values, updated_at=sa.func.now())
        .returning(col(PostDeliveryRow.id))
    )
    try:
        changed = session.execute(statement).first() is not None
        session.commit()
    except BaseException:
        session.rollback()
        raise
    return changed


def record_posted(
    session: Session, posting_try: PostingTry, *, platform_post_id: str | None, address: str
) -> bool:
    """The video is on the platform. ``False`` when that try was no longer ``posting``: the
    caller must say so in the log, because the video is out there all the same."""
    return _change_running_try(
        session,
        posting_try,
        {
            "status": "posted",
            "platform_post_id": platform_post_id,
            "address": address,
            "posted_at": sa.func.now(),
            "may_already_be_posted": False,
        },
    )


def record_posting_failure(
    session: Session,
    posting_try: PostingTry,
    *,
    reason: str,
    may_already_be_posted: bool = False,
) -> bool:
    """The try failed, with the reason in plain words. ``may_already_be_posted`` is about this try:
    ``False`` never takes away what an earlier one left."""
    values: dict[str, object] = {"status": "failed", "failure_reason": reason}
    if may_already_be_posted:
        values["may_already_be_posted"] = True
    return _change_running_try(session, posting_try, values)


def save_container_before_publishing(
    session: Session,
    posting_try: PostingTry,
    *,
    instagram_container_id: str,
    instagram_container_account_id: str,
) -> bool:
    """Remember what is about to be published. Publish only when this gives ``True``."""
    return _change_running_try(
        session,
        posting_try,
        {
            "instagram_container_id": instagram_container_id,
            "instagram_container_account_id": instagram_container_account_id,
        },
    )


def forget_container(session: Session, posting_try: PostingTry) -> bool:
    """Instagram said the earlier container was never published, so there is nothing left to ask."""
    return _change_running_try(
        session,
        posting_try,
        {"instagram_container_id": None, "instagram_container_account_id": None},
    )


def record_stopped_postings(
    session: Session,
    platform: PostPlatform,
    *,
    reason: str,
    may_already_be_posted: bool = False,
    with_saved_container: bool | None = None,
) -> int:
    """At server startup: a platform's delivery still ``posting`` stopped with the earlier server.
    Fails each with the reason, and returns how many there were. ``with_saved_container`` keeps only
    those that have (or haven't) an ``instagram_container_id``, which stays.
    ``may_already_be_posted`` is as in ``record_posting_failure``."""
    values: dict[str, object] = {"status": "failed", "failure_reason": reason}
    if may_already_be_posted:
        values["may_already_be_posted"] = True
    statement = (
        update(PostDeliveryRow)
        .where(col(PostDeliveryRow.platform) == platform, col(PostDeliveryRow.status) == "posting")
        .values(**values, updated_at=sa.func.now())
        .returning(col(PostDeliveryRow.id))
    )
    if with_saved_container is not None:
        has_container = col(PostDeliveryRow.instagram_container_id).is_not(None)
        statement = statement.where(
            has_container if with_saved_container else sa.not_(has_container)
        )
    try:
        stopped = session.execute(statement).all()
        session.commit()
    except BaseException:
        session.rollback()
        raise
    return len(stopped)
