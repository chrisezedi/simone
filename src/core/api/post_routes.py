"""The review-post routes: press Publish on a finished video, read the post Simone wrote, change
it, ask for another draft, and post it to every ticked account.

- ``POST /briefs/{id}/post/open``: Publish. Makes the post and queues its first draft. It asks no
  platform anything, so a YouTube login that ran out never blocks Instagram.
- ``GET /briefs/{id}/post``: the post and where it can go, for the review panel.
- ``POST /briefs/{id}/post/edit``: the owner's changes to the title, description and privacy.
- ``POST /briefs/{id}/post/write-again``: another draft.
- ``POST /briefs/{id}/post/send``: the Post button (``send_post``).

Every refusal is a plain sentence. Nothing here puts a token, code, secret or key in a reply: the
access tokens go only to the posting jobs, and the login address holds only Google's own page
address, Simone's public client id and a one-time state.
"""

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from agents.publisher.credits_line import summarise_credits
from agents.publisher.instagram_connection import InstagramConnection
from agents.publisher.post_draft_clean_up import fallback_post_title_from_topic
from agents.publisher.post_draft_number_check import keep_numbers_still_in_text
from core.api.board_only_requests import board_only_guard
from core.api.connected_accounts_routes import ConnectedAccountsDependencies
from core.api.models import ErrorOut
from core.api.post_accounts import PostAccountOut, PostAccountsReader
from core.api.post_text_limits import (
    sentence_for_angle_brackets,
    sentence_for_description,
    sentence_for_title,
)
from core.api.send_post import (
    INVALID_SEND_REQUEST,
    NO_POST_YET,
    SERVER_IS_STOPPING,
    PostingQueue,
    PostSender,
    SendPostOut,
    SendPostRequest,
)
from core.config import Settings
from core.db.briefs_repo import get_stored_brief_document
from core.db.connection import SessionFactory
from core.db.posts_repo import (
    PostDraftStatus,
    PostPrivacy,
    PostRecord,
    edit_post,
    get_post_for_brief,
    interrupt_writing_draft_for_brief,
    make_post_for_finished_video,
    start_another_draft,
)
from core.db.videos_repo import VideoRecord, get_video_for_brief

logger = logging.getLogger(__name__)

NOT_FOUND = "not found"
NO_FINISHED_VIDEO = "This brief has no finished video yet."
VIDEO_IS_BEING_POSTED = "The video is being posted, so its text can't be changed right now."
POSTED_EVERYWHERE = "The video is posted everywhere already, so its text can't be changed here."
ALREADY_POSTED_SO_NO_NEW_DRAFT = (
    "The video is already posted, so Simone can't write its text again. You can still edit it "
    "yourself for the accounts that don't have it."
)
CANNOT_EDIT_WHILE_WRITING = "A draft is being written. Wait for it to finish before editing."
ALREADY_WRITING_A_DRAFT = "A draft is already being written."
EDITS_NEED_CONSENT = (
    "You've changed this text yourself, and writing again replaces your changes. "
    "Say you want that to go ahead."
)
INVALID_EDIT_REQUEST = (
    "The change wasn't understood: the title and description are text, and privacy is "
    "public, unlisted or private."
)
INVALID_WRITE_AGAIN_REQUEST = (
    "Say whether to replace your edits: replace_my_edits is true or false."
)

_INVALID_BODY_SENTENCES: Mapping[str, str] = {
    "edit": INVALID_EDIT_REQUEST,
    "write-again": INVALID_WRITE_AGAIN_REQUEST,
    "send": INVALID_SEND_REQUEST,
}
_POST_BUTTON_PATH = re.compile(r"^/briefs/[^/]+/post/(edit|write-again|send)$")


def plain_sentence_for_unreadable_post_request(path: str) -> str | None:
    """The sentence for a post button's body that can't be read, or ``None`` when ``path`` is
    not one of the post buttons that need a body."""
    found = _POST_BUTTON_PATH.match(path)
    return None if found is None else _INVALID_BODY_SENTENCES[found.group(1)]


class PostJobQueue(PostingQueue, Protocol):
    """Where the routes queue draft jobs and posting jobs; the server's worker pool is behind
    it."""

    def queue_draft(self, brief_id: str) -> bool:
        """Queue the draft job of a post whose draft is ``writing``. False when the pool had
        been stopped, in which case nothing was queued."""
        ...


class OpenPostOut(BaseModel):
    """``ready``: the post is there, open the panel."""

    outcome: Literal["ready"]


class EditPostRequest(BaseModel):
    title: str | None = None
    description: str | None = None
    privacy: PostPrivacy | None = None


class WriteAgainRequest(BaseModel):
    replace_my_edits: bool


class WriteAgainOut(BaseModel):
    draft_status: Literal["writing"]


class PostOut(BaseModel):
    """The post as the review panel shows it."""

    can_edit: bool  # false while a draft is written, while posting, and once it is everywhere
    can_write_again: bool  # as can_edit, and false once any platform has the video
    draft_status: PostDraftStatus
    draft_failure_reason: str | None
    title: str
    description: str
    credits_line: str | None
    privacy: PostPrivacy
    has_ai_content: bool
    edited_by_owner: bool
    numbers_to_check: list[str]  # only numbers still in the title or description
    accounts: list[PostAccountOut]  # every platform, YouTube first


@dataclass(frozen=True)
class _FinishedVideoFacts:
    """What the post is made from: the brief's topic and its finished video's credits."""

    topic: str
    video: VideoRecord


def _credit_entries_of(video: VideoRecord) -> list[Mapping[str, object]]:
    """The video's credit entries as mappings. An entry that isn't one is kept as an empty
    entry, which counts as a possible CC BY picture: a credit is never dropped silently."""
    entries: list[Mapping[str, object]] = []
    for stored_entry in video.credits or []:
        if isinstance(stored_entry, dict):
            entries.append({str(key): value for key, value in stored_entry.items()})
        else:
            logger.warning("A saved credit isn't readable; crediting it to be safe.")
            entries.append({})
    return entries


def _text_after_edit(request: EditPostRequest, post: PostRecord) -> tuple[str, str]:
    """The title and description the post would have after this edit."""
    title = post.title if request.title is None else request.title
    description = post.description if request.description is None else request.description
    return title, description


def plain_sentence_for_refused_edit(request: EditPostRequest, post: PostRecord) -> str | None:
    """The sentence for an edit that breaks a limit, or ``None`` when it is fine. An edit doesn't
    know which accounts are ticked, so Instagram's shorter limit waits until Post is pressed."""
    refusal: str | None = None
    if request.title is not None:
        refusal = sentence_for_title(request.title, is_needed=True)
    if refusal is None and request.description is not None:
        refusal = sentence_for_description(
            request.description, post.credits_line, goes_to_instagram=False
        )
    return refusal or sentence_for_angle_brackets(*_text_after_edit(request, post))


@dataclass(frozen=True)
class _PostRoutes:
    """What reading, editing and drafting a post need, so each route stays a few lines."""

    session_factory: SessionFactory
    accounts_reader: PostAccountsReader
    job_queue: PostJobQueue

    # --- Publish ---------------------------------------------------------------------------

    def open_post(self, brief_id: str) -> OpenPostOut:
        """Publish: refuse what can be refused, then make the post."""
        finished_video = self._finished_video_or_refuse(brief_id)
        if not self.job_queue.is_accepting():
            raise HTTPException(status_code=503, detail=SERVER_IS_STOPPING)
        self._make_post_and_queue_its_first_draft(brief_id, finished_video)
        return OpenPostOut(outcome="ready")

    def _finished_video_or_refuse(self, brief_id: str) -> _FinishedVideoFacts:
        with self.session_factory() as session:
            stored_brief = get_stored_brief_document(session, brief_id)
            video = get_video_for_brief(session, brief_id)
        if stored_brief is None:
            raise HTTPException(status_code=404, detail=NOT_FOUND)
        if video is None or video.status != "ready":
            raise HTTPException(status_code=409, detail=NO_FINISHED_VIDEO)
        return _FinishedVideoFacts(topic=stored_brief.topic, video=video)

    def _make_post_and_queue_its_first_draft(
        self, brief_id: str, finished_video: _FinishedVideoFacts
    ) -> None:
        """Only the request that made the post queues its draft, so two presses at once make one
        draft job. If the pool stopped meanwhile, the draft is marked interrupted."""
        credits = summarise_credits(_credit_entries_of(finished_video.video))
        with self.session_factory() as session:
            outcome = make_post_for_finished_video(
                session,
                brief_id,
                title=fallback_post_title_from_topic(finished_video.topic),
                credits_line=credits.credits_line,
                has_ai_content=credits.has_ai_content,
            )
        if outcome == "no_finished_video":
            raise HTTPException(status_code=409, detail=NO_FINISHED_VIDEO)
        if outcome == "made":
            self._queue_draft_or_interrupt_it(brief_id)

    def _queue_draft_or_interrupt_it(self, brief_id: str) -> None:
        if self.job_queue.queue_draft(brief_id):
            return
        with self.session_factory() as session:
            interrupt_writing_draft_for_brief(session, brief_id)
        raise HTTPException(status_code=503, detail=SERVER_IS_STOPPING)

    # --- reading ---------------------------------------------------------------------------

    def read_post(self, brief_id: str) -> PostOut:
        return self._post_out(self._post_or_refuse(brief_id))

    def _post_or_refuse(self, brief_id: str) -> PostRecord:
        with self.session_factory() as session:
            post = get_post_for_brief(session, brief_id)
        if post is None:
            raise HTTPException(status_code=404, detail=NO_POST_YET)
        return post

    def _video_path(self, brief_id: str) -> Path | None:
        with self.session_factory() as session:
            video = get_video_for_brief(session, brief_id)
        return None if video is None or video.video_path is None else Path(video.video_path)

    def _post_out(self, post: PostRecord) -> PostOut:
        video_path = self._video_path(post.brief_id)
        return PostOut(
            can_edit=post.can_edit,
            can_write_again=post.can_write_again,
            draft_status=post.draft_status,
            draft_failure_reason=post.draft_failure_reason,
            title=post.title,
            description=post.description,
            credits_line=post.credits_line,
            privacy=post.privacy,
            has_ai_content=post.has_ai_content,
            edited_by_owner=post.edited_by_owner,
            numbers_to_check=keep_numbers_still_in_text(
                post.numbers_to_check, f"{post.title}\n{post.description}"
            ),
            accounts=self.accounts_reader.accounts_of(post, video_path),
        )

    # --- editing ---------------------------------------------------------------------------

    def edit(self, brief_id: str, request: EditPostRequest) -> PostOut:
        post = self._post_or_refuse(brief_id)
        refusal = plain_sentence_for_refused_edit(request, post)
        if refusal is not None:
            raise HTTPException(status_code=400, detail=refusal)
        with self.session_factory() as session:
            outcome = edit_post(
                session,
                brief_id,
                title=request.title,
                description=request.description,
                privacy=request.privacy,
            )
        if outcome == "no_such_post":
            raise HTTPException(status_code=404, detail=NO_POST_YET)
        if outcome == "being_posted":
            raise HTTPException(status_code=409, detail=VIDEO_IS_BEING_POSTED)
        if outcome == "posted_everywhere":
            raise HTTPException(status_code=409, detail=POSTED_EVERYWHERE)
        if outcome == "draft_being_written":
            raise HTTPException(status_code=409, detail=CANNOT_EDIT_WHILE_WRITING)
        return self.read_post(brief_id)

    # --- write again -----------------------------------------------------------------------

    def write_again(self, brief_id: str, request: WriteAgainRequest) -> WriteAgainOut:
        with self.session_factory() as session:
            outcome = start_another_draft(
                session, brief_id, replace_owner_edits=request.replace_my_edits
            )
        if outcome == "no_such_post":
            raise HTTPException(status_code=404, detail=NO_POST_YET)
        if outcome == "being_posted":
            raise HTTPException(status_code=409, detail=VIDEO_IS_BEING_POSTED)
        if outcome == "already_posted":
            raise HTTPException(status_code=409, detail=ALREADY_POSTED_SO_NO_NEW_DRAFT)
        if outcome == "already_writing":
            raise HTTPException(status_code=409, detail=ALREADY_WRITING_A_DRAFT)
        if outcome == "owner_edits_need_consent":
            raise HTTPException(status_code=409, detail=EDITS_NEED_CONSENT)
        self._queue_draft_or_interrupt_it(brief_id)
        return WriteAgainOut(draft_status="writing")


def add_post_routes(
    app: FastAPI,
    *,
    settings: Settings,
    session_factory: SessionFactory,
    account_dependencies: ConnectedAccountsDependencies,
    instagram: InstagramConnection,
    job_queue: PostJobQueue,
) -> None:
    """Add the five post routes. They share the Connected accounts routes' login attempts, HTTP
    client, clock and Instagram connection. Plain ``def`` routes, so waiting on Google or
    Instagram never blocks the server's event loop."""
    accounts_reader = PostAccountsReader(
        settings, session_factory, instagram, account_dependencies.now
    )
    routes = _PostRoutes(session_factory, accounts_reader, job_queue)
    sender = PostSender(settings, session_factory, account_dependencies, instagram, job_queue)
    foreign_websites_refused = board_only_guard(settings)

    @app.post(
        "/briefs/{brief_id}/post/open",
        dependencies=foreign_websites_refused,
        response_model=OpenPostOut,
        responses={
            403: {"model": ErrorOut},
            404: {"model": ErrorOut},
            409: {"model": ErrorOut},
            503: {"model": ErrorOut},
        },
    )
    def post_open(brief_id: str) -> OpenPostOut:
        """Publish: make the video's post and queue its first draft."""
        return routes.open_post(brief_id)

    @app.get(
        "/briefs/{brief_id}/post",
        response_model=PostOut,
        responses={404: {"model": ErrorOut}},
    )
    def get_post(brief_id: str) -> PostOut:
        """The video's post, for the review panel."""
        return routes.read_post(brief_id)

    @app.post(
        "/briefs/{brief_id}/post/edit",
        dependencies=foreign_websites_refused,
        response_model=PostOut,
        responses={
            400: {"model": ErrorOut},
            403: {"model": ErrorOut},
            404: {"model": ErrorOut},
            409: {"model": ErrorOut},
        },
    )
    def post_edit(brief_id: str, request: EditPostRequest) -> PostOut:
        """Save the owner's changes to the title, description and privacy."""
        return routes.edit(brief_id, request)

    @app.post(
        "/briefs/{brief_id}/post/write-again",
        dependencies=foreign_websites_refused,
        status_code=202,
        response_model=WriteAgainOut,
        responses={
            400: {"model": ErrorOut},
            403: {"model": ErrorOut},
            404: {"model": ErrorOut},
            409: {"model": ErrorOut},
            503: {"model": ErrorOut},
        },
    )
    def post_write_again(brief_id: str, request: WriteAgainRequest) -> WriteAgainOut:
        """Write another draft. It replaces the owner's edits only with their say-so."""
        return routes.write_again(brief_id, request)

    @app.post(
        "/briefs/{brief_id}/post/send",
        dependencies=foreign_websites_refused,
        status_code=202,
        response_model=SendPostOut,
        responses={
            400: {"model": ErrorOut},
            403: {"model": ErrorOut},
            404: {"model": ErrorOut},
            409: {"model": ErrorOut},
            503: {"model": ErrorOut},
        },
    )
    def post_send(brief_id: str, request: SendPostRequest) -> SendPostOut:
        """Post the video to every ticked account with the text on screen. When the YouTube login
        no longer works, nothing is posted anywhere and the reply is Google's login address."""
        return sender.send(brief_id, request)
