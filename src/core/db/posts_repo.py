"""Persistence for posts: the post Simone prepares for one finished video (publisher agent).

One post per video holds the text every platform gets. How sending it to each platform went is in
its deliveries (``post_deliveries_repo``). Posting, editing and Write again all lock the post's row
first and then read its deliveries, so none of them can slip in between another's check and write.

A post is made when the owner presses Publish on a finished video, with the title, credits line
and AI flag its caller worked out, an empty description and its first draft ``writing``. A
draft's life: ``writing`` -> ``ready`` (the text is replaced) or ``failed`` (with a plain-words
reason; the old text stays). Every write by the draft job is guarded on the draft still being
written, so a late write after shutdown changes nothing.

Drafts are told apart without a column of their own: starting a draft (the first, when the post
is made, or another, by ``start_another_draft``) sets the post's ``updated_at``, and nothing
touches it again while the draft is being written (an edit is refused meanwhile, and ending the
draft ends the writing). The job reads that moment when it starts, and the guard of every one of
its writes holds it to the same value. A late job of an older draft therefore finds the newer
draft's moment on the row and changes nothing.

Posts are found by the brief of their video, as everything else on the board is.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlmodel import Session, col, select, update

from core.db.models import PostRow, VideoRow
from core.db.post_deliveries_repo import (
    DeliveryRecord,
    PostingTry,
    PostPlatform,
    is_being_posted,
    is_posted_anywhere,
    is_posted_everywhere,
    mark_platforms_posting_without_commit,
    read_deliveries_of_brief,
)

__all__ = [
    "DRAFT_INTERRUPTED_REASON",
    "EditPostOutcome",
    "MakePostOutcome",
    "PlatformAlreadyTaken",
    "PostDraftStatus",
    "PostPrivacy",
    "PostRecord",
    "StartDraftOutcome",
    "StartPostingRefusal",
    "edit_post",
    "fail_draft",
    "finish_draft",
    "get_post_for_brief",
    "interrupt_writing_draft_for_brief",
    "interrupt_writing_drafts",
    "make_post_for_finished_video",
    "record_draft_prompt_and_model",
    "start_another_draft",
    "start_posting",
]

PostDraftStatus = Literal["writing", "ready", "failed"]
PostPrivacy = Literal["public", "unlisted", "private"]

MakePostOutcome = Literal[
    "made",  # this call made the post; the caller queues its first draft
    "already_there",  # another call made it first (or earlier)
    "no_finished_video",  # no such brief, or its video is not ready
]
StartDraftOutcome = Literal[
    "started",  # the draft is now writing; the caller submits the job
    "no_such_post",
    "being_posted",
    "already_posted",  # a platform has the video; the owner can still edit by hand
    "already_writing",
    "owner_edits_need_consent",  # the owner edited and did not agree to replace their edits
]
EditPostOutcome = Literal[
    "saved", "no_such_post", "being_posted", "posted_everywhere", "draft_being_written"
]
StartPostingRefusal = Literal["no_such_post", "draft_being_written"]

# The reason a draft cut off by a restart or shutdown shows on the panel.
DRAFT_INTERRUPTED_REASON = "Simone was stopped while writing it"


@dataclass(frozen=True)
class PlatformAlreadyTaken:
    """The platform already has the video, or is getting it, so nothing was started anywhere."""

    platform: PostPlatform


@dataclass(frozen=True)
class PostRecord:
    """One video's post row, as stored, with the brief its video belongs to and its deliveries
    in the board's platform order."""

    brief_id: str
    draft_status: PostDraftStatus
    draft_failure_reason: str | None
    title: str
    description: str
    credits_line: str | None
    edited_by_owner: bool
    has_ai_content: bool
    numbers_to_check: list[str]
    privacy: PostPrivacy
    draft_cost_usd: Decimal
    prompt_version: int | None
    model: str | None
    langfuse_trace_id: str | None
    created_at: datetime
    updated_at: datetime
    deliveries: tuple[DeliveryRecord, ...]

    def delivery_on(self, platform: PostPlatform) -> DeliveryRecord | None:
        """How sending it to ``platform`` is going; ``None`` when it was never sent there."""
        return next((found for found in self.deliveries if found.platform == platform), None)

    def posting_try_on(self, platform: PostPlatform) -> PostingTry:
        """The latest try on ``platform``, which must have one (``start_posting`` made it)."""
        delivery = self.delivery_on(platform)
        if delivery is None:
            raise ValueError(f"the post of brief {self.brief_id} was never sent to {platform}")
        return PostingTry(self.brief_id, platform, delivery.started_at)

    @property
    def can_edit(self) -> bool:
        """The text can change until it is being posted or is on every platform, except while a
        draft is being written."""
        return not (
            self.draft_status == "writing"
            or is_being_posted(self.deliveries)
            or is_posted_everywhere(self.deliveries)
        )

    @property
    def can_write_again(self) -> bool:
        """Simone can write another draft until the first platform has the video."""
        return self.can_edit and not is_posted_anywhere(self.deliveries)


_DRAFT_STATUS_BY_NAME: dict[str, PostDraftStatus] = {
    "writing": "writing",
    "ready": "ready",
    "failed": "failed",
}
_PRIVACY_BY_NAME: dict[str, PostPrivacy] = {
    "public": "public",
    "unlisted": "unlisted",
    "private": "private",
}


def _record_from_row(
    brief_id: str, row: PostRow, deliveries: tuple[DeliveryRecord, ...]
) -> PostRecord:
    # The database enums allow only the names looked up here.
    return PostRecord(
        brief_id=brief_id,
        draft_status=_DRAFT_STATUS_BY_NAME[row.draft_status],
        draft_failure_reason=row.draft_failure_reason,
        title=row.title,
        description=row.description,
        credits_line=row.credits_line,
        edited_by_owner=row.edited_by_owner,
        has_ai_content=row.has_ai_content,
        numbers_to_check=[str(number) for number in row.numbers_to_check],
        privacy=_PRIVACY_BY_NAME[row.privacy],
        draft_cost_usd=row.draft_cost_usd,
        prompt_version=row.prompt_version,
        model=row.model,
        langfuse_trace_id=row.langfuse_trace_id,
        created_at=row.created_at,
        updated_at=row.updated_at,
        deliveries=deliveries,
    )


def _video_id_of_brief(brief_id: str) -> sa.ScalarSelect[int]:
    return sa.select(col(VideoRow.id)).where(col(VideoRow.brief_id) == brief_id).scalar_subquery()


def _is_post_of_brief(brief_id: str) -> sa.ColumnElement[bool]:
    return col(PostRow.video_id) == _video_id_of_brief(brief_id)


def _is_draft_being_written(
    brief_id: str, draft_started_at: datetime | None
) -> list[sa.ColumnElement[bool]]:
    """The conditions of a draft being written; with ``draft_started_at``, of that very draft
    (the one that was started at that moment), not a newer one."""
    conditions = [
        _is_post_of_brief(brief_id),
        col(PostRow.draft_status) == "writing",
    ]
    if draft_started_at is not None:
        conditions.append(col(PostRow.updated_at) == draft_started_at)
    return conditions


def _commit_and_say_if_changed(session: Session, statement: sa.Update) -> bool:
    """Run one guarded update and commit; ``True`` when it changed a row."""
    try:
        changed = session.execute(statement.returning(col(PostRow.id))).first() is not None
        session.commit()
    except BaseException:
        session.rollback()
        raise
    return changed


def get_post_for_brief(session: Session, brief_id: str) -> PostRecord | None:
    """The post of the brief's video, or ``None`` when it has none."""
    row = session.exec(
        select(PostRow).where(_is_post_of_brief(brief_id)).execution_options(populate_existing=True)
    ).one_or_none()
    if row is None:
        return None
    return _record_from_row(brief_id, row, read_deliveries_of_brief(session, brief_id))


# --- making the post -------------------------------------------------------------------------


def make_post_for_finished_video(
    session: Session,
    brief_id: str,
    *,
    title: str,
    credits_line: str | None,
    has_ai_content: bool,
) -> MakePostOutcome:
    """Make the brief's post, with the caller's title (the cleaned topic), no description, the
    credits line and AI flag worked out from the video's credits, and its first draft
    ``writing``. They are stored at once, so a first draft that fails still leaves the credits
    line the CC BY licences need. Two requests at once make one post: the other hears
    ``already_there``."""
    video_id = session.execute(
        sa.select(col(VideoRow.id)).where(
            col(VideoRow.brief_id) == brief_id, col(VideoRow.status) == "ready"
        )
    ).scalar_one_or_none()
    if video_id is None:
        return "no_finished_video"
    statement = (
        postgres_insert(PostRow)
        .values(
            video_id=video_id,
            draft_status="writing",
            title=title,
            description="",
            credits_line=credits_line,
            has_ai_content=has_ai_content,
        )
        .on_conflict_do_nothing(constraint="uq_posts_video_id")
        .returning(col(PostRow.id))
    )
    try:
        made = session.execute(statement).first() is not None
        session.commit()
    except BaseException:
        session.rollback()
        raise
    return "made" if made else "already_there"


# --- writing another draft -------------------------------------------------------------------


def start_another_draft(
    session: Session, brief_id: str, *, replace_owner_edits: bool
) -> StartDraftOutcome:
    """Start another draft on a post whose draft is ready or failed. The old text stays until a
    draft finishes. One transaction with the post's row locked, so two requests cannot both
    start a draft. Refused when the owner has edited their text and has not agreed to replace
    it, while the post is being posted, and once a platform has the video."""
    try:
        outcome = _start_draft(session, brief_id, replace_owner_edits)
        session.commit()
    except BaseException:
        session.rollback()
        raise
    return outcome


def _start_draft(session: Session, brief_id: str, replace_owner_edits: bool) -> StartDraftOutcome:
    row = session.execute(
        sa.select(col(PostRow.draft_status), col(PostRow.edited_by_owner))
        .where(_is_post_of_brief(brief_id))
        .with_for_update()
    ).first()
    if row is None:
        return "no_such_post"
    draft_status, edited_by_owner = row
    deliveries = read_deliveries_of_brief(session, brief_id)
    if is_being_posted(deliveries):
        return "being_posted"
    if is_posted_anywhere(deliveries):
        return "already_posted"
    if draft_status == "writing":
        return "already_writing"
    if edited_by_owner and not replace_owner_edits:
        return "owner_edits_need_consent"
    session.execute(
        update(PostRow)
        .where(_is_post_of_brief(brief_id))
        .values(
            draft_status="writing",
            draft_failure_reason=None,
            prompt_version=None,
            model=None,
            langfuse_trace_id=None,
            updated_at=sa.func.now(),
        )
    )
    return "started"


# --- guarded writes by the draft job ---------------------------------------------------------


def record_draft_prompt_and_model(
    session: Session,
    brief_id: str,
    *,
    draft_started_at: datetime,
    prompt_version: int,
    model: str,
) -> bool:
    """Record the prompt version and model the draft is written with; ``False`` when that draft
    (the one started at ``draft_started_at``) is not being written any more. ``updated_at`` is
    left alone, because it is what tells this draft from a newer one."""
    statement = (
        update(PostRow)
        .where(*_is_draft_being_written(brief_id, draft_started_at))
        .values(prompt_version=prompt_version, model=model)
    )
    return _commit_and_say_if_changed(session, statement)


def finish_draft(
    session: Session,
    brief_id: str,
    *,
    draft_started_at: datetime,
    title: str,
    description: str,
    numbers_to_check: list[str],
    cost_usd: float,
    langfuse_trace_id: str | None,
) -> bool:
    """Replace the post's text with the finished draft, clear the owner's edit mark, and add the
    draft's cost; ``False`` when that draft (the one started at ``draft_started_at``) was not
    being written any more. The credits line and AI flag were stored when the post was made and
    are left alone."""
    statement = (
        update(PostRow)
        .where(*_is_draft_being_written(brief_id, draft_started_at))
        .values(
            draft_status="ready",
            draft_failure_reason=None,
            title=title,
            description=description,
            numbers_to_check=numbers_to_check,
            edited_by_owner=False,
            draft_cost_usd=col(PostRow.draft_cost_usd) + cost_usd,
            langfuse_trace_id=langfuse_trace_id,
            updated_at=sa.func.now(),
        )
    )
    return _commit_and_say_if_changed(session, statement)


def fail_draft(
    session: Session,
    brief_id: str,
    *,
    reason: str,
    cost_usd: float,
    langfuse_trace_id: str | None = None,
    draft_started_at: datetime | None = None,
) -> bool:
    """Mark the draft ``failed`` with a plain-words reason and add its cost. The text stays;
    ``False`` when no draft was being written. A draft job passes ``draft_started_at`` so it can
    only fail its own draft; without it, whichever draft is being written is failed."""
    statement = (
        update(PostRow)
        .where(*_is_draft_being_written(brief_id, draft_started_at))
        .values(
            draft_status="failed",
            draft_failure_reason=reason,
            draft_cost_usd=col(PostRow.draft_cost_usd) + cost_usd,
            langfuse_trace_id=langfuse_trace_id,
            updated_at=sa.func.now(),
        )
    )
    return _commit_and_say_if_changed(session, statement)


# --- interrupted drafts ----------------------------------------------------------------------


def _interrupt_statement(*conditions: sa.ColumnElement[bool]) -> sa.Update:
    return (
        update(PostRow)
        .where(col(PostRow.draft_status) == "writing", *conditions)
        .values(
            draft_status="failed",
            draft_failure_reason=DRAFT_INTERRUPTED_REASON,
            updated_at=sa.func.now(),
        )
    )


def interrupt_writing_drafts(session: Session) -> list[str]:
    """At server startup: every draft still ``writing`` died with an earlier server, because
    draft jobs live inside the server process. Marks them failed (``DRAFT_INTERRUPTED_REASON``)
    and returns their brief ids, oldest first. Nothing restarts by itself: the owner presses
    Write again."""
    interrupted_video_ids = _interrupt_statement().returning(col(PostRow.video_id))
    try:
        video_ids = [int(row[0]) for row in session.execute(interrupted_video_ids).all()]
        brief_ids = session.execute(
            sa.select(col(VideoRow.brief_id))
            .where(col(VideoRow.id).in_(video_ids))
            .order_by(col(VideoRow.brief_id))
        ).all()
        session.commit()
    except BaseException:
        session.rollback()
        raise
    return [str(row[0]) for row in brief_ids]


def interrupt_writing_draft_for_brief(session: Session, brief_id: str) -> bool:
    """At shutdown: fail one brief's draft that is still being written
    (``DRAFT_INTERRUPTED_REASON``); ``False`` when it was not writing."""
    statement = _interrupt_statement(_is_post_of_brief(brief_id))
    return _commit_and_say_if_changed(session, statement)


# --- the owner's edit ------------------------------------------------------------------------


def edit_post(
    session: Session,
    brief_id: str,
    *,
    title: str | None = None,
    description: str | None = None,
    privacy: PostPrivacy | None = None,
) -> EditPostOutcome:
    """Save the owner's changes: only the fields given. Changing the title or the description
    marks the post as edited by the owner (a changed privacy alone does not). Refused while a
    draft is being written, while it is being posted, or once every platform has it. The text
    limits are the caller's to check; the table refuses a title over 100 or a description over
    5,000."""
    try:
        outcome = _save_edit(session, brief_id, title, description, privacy)
        session.commit()
    except BaseException:
        session.rollback()
        raise
    return outcome


def _save_edit(
    session: Session,
    brief_id: str,
    title: str | None,
    description: str | None,
    privacy: PostPrivacy | None,
) -> EditPostOutcome:
    row = session.execute(
        sa.select(
            col(PostRow.draft_status),
            col(PostRow.title),
            col(PostRow.description),
        )
        .where(_is_post_of_brief(brief_id))
        .with_for_update()
    ).first()
    if row is None:
        return "no_such_post"
    draft_status, stored_title, stored_description = row
    deliveries = read_deliveries_of_brief(session, brief_id)
    if is_being_posted(deliveries):
        return "being_posted"
    if is_posted_everywhere(deliveries):
        return "posted_everywhere"
    if draft_status == "writing":
        return "draft_being_written"
    values: dict[str, object] = {"updated_at": sa.func.now()}
    if title is not None:
        values["title"] = title
    if description is not None:
        values["description"] = description
    if privacy is not None:
        values["privacy"] = privacy
    text_changed = (title is not None and title != stored_title) or (
        description is not None and description != stored_description
    )
    if text_changed:
        values["edited_by_owner"] = True
    session.execute(update(PostRow).where(_is_post_of_brief(brief_id)).values(**values))
    return "saved"


# --- posting ---------------------------------------------------------------------------------


def start_posting(
    session: Session,
    brief_id: str,
    *,
    platforms: Sequence[PostPlatform],
    title: str,
    description: str,
    privacy: PostPrivacy,
) -> PostRecord | PlatformAlreadyTaken | StartPostingRefusal:
    """Store exactly what the owner approved and start a try on every one of ``platforms``, or
    change nothing at all. One transaction with the post's row locked, so two presses at once
    start one try on each platform: the other hears ``PlatformAlreadyTaken``.

    Gives the post as it was stored in that transaction. The jobs use this copy, so nothing saved
    later can change what they send."""
    try:
        outcome = _start_posting(session, brief_id, platforms, title, description, privacy)
        session.commit()
    except BaseException:
        session.rollback()
        raise
    return outcome


def _start_posting(
    session: Session,
    brief_id: str,
    platforms: Sequence[PostPlatform],
    title: str,
    description: str,
    privacy: PostPrivacy,
) -> PostRecord | PlatformAlreadyTaken | StartPostingRefusal:
    locked_post = session.execute(
        sa.select(col(PostRow.id), col(PostRow.draft_status))
        .where(_is_post_of_brief(brief_id))
        .with_for_update()
    ).first()
    if locked_post is None:
        return "no_such_post"
    post_id, draft_status = locked_post
    for delivery in read_deliveries_of_brief(session, brief_id):
        if delivery.platform in platforms and delivery.status != "failed":
            return PlatformAlreadyTaken(delivery.platform)
    if draft_status == "writing":
        return "draft_being_written"
    session.execute(
        update(PostRow)
        .where(col(PostRow.id) == post_id)
        .values(title=title, description=description, privacy=privacy, updated_at=sa.func.now())
    )
    mark_platforms_posting_without_commit(session, post_id, platforms)
    started_post = get_post_for_brief(session, brief_id)
    return "no_such_post" if started_post is None else started_post
