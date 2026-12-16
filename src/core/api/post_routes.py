"""The review-post routes: press Publish on a finished video, read the post Simone wrote, change
it, ask for another draft, and post it to YouTube.

- ``POST /briefs/{id}/post/open``: Publish. Checks that the saved Google login still works
  (before anything is made), then makes the post and queues its first draft; or hands back
  Google's login address when a new login is needed.
- ``GET /briefs/{id}/post``: the post, for the review panel.
- ``POST /briefs/{id}/post/edit``: the owner's changes to the title, description and privacy.
- ``POST /briefs/{id}/post/write-again``: another draft.
- ``POST /briefs/{id}/post/post-to-youtube``: the final button. Uploads the video with exactly
  the text and privacy on screen.

Every refusal is a plain sentence. Nothing here puts a token, code, secret or key in a reply: the
access token Google hands back during the login check goes only to the upload, and the login
address holds only Google's own page address, Simone's public client id and a one-time state.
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
from agents.publisher.google_addresses import GoogleAddresses
from agents.publisher.google_login import YouTubeKeys
from agents.publisher.post_draft_clean_up import (
    BLANK_LINE_BEFORE_CREDITS,
    DESCRIPTION_LIMIT,
    TITLE_LIMIT,
    fallback_post_title_from_topic,
)
from agents.publisher.post_draft_number_check import keep_numbers_still_in_text
from agents.publisher.post_to_youtube_job import PostToUpload
from agents.publisher.postable_file_check import (
    FILE_MOVED_SENTENCE,
    reason_video_file_cannot_be_posted,
)
from agents.publisher.stored_login_check import (
    StoredLoginProblem,
    StoredLoginWorks,
    check_stored_login,
)
from agents.publisher.youtube_upload import youtube_address_of
from core.api.board_only_requests import board_only_guard
from core.api.connected_accounts_routes import (
    BOARD_ADDRESS_NEEDED,
    BOARD_ADDRESS_NOT_ALLOWED,
    ConnectedAccountsDependencies,
    board_address_is_allowed,
    require_youtube_keys_and_google_addresses,
    start_google_login,
)
from core.api.models import ErrorOut
from core.config import Settings
from core.db.briefs_repo import get_stored_brief_document
from core.db.connected_accounts_repo import get_connected_account
from core.db.connection import SessionFactory
from core.db.posts_repo import (
    PostDraftStatus,
    PostPrivacy,
    PostRecord,
    PostStatus,
    edit_post,
    get_post_for_brief,
    interrupt_writing_draft_for_brief,
    make_post_for_finished_video,
    record_posting_failure,
    start_another_draft,
    start_posting,
)
from core.db.videos_repo import VideoRecord, get_video_for_brief

logger = logging.getLogger(__name__)

NOT_FOUND = "not found"
NO_FINISHED_VIDEO = "This brief has no finished video yet."
NO_POST_YET = "This video has no post yet."
GOOGLE_UNREACHABLE = "Couldn't reach Google. Check your internet and try again."
GOOGLE_REFUSES_THE_KEYS = "Google didn't accept the YouTube keys in .env"
SERVER_IS_STOPPING = "The server is shutting down. Try again once it is back."
POST_IS_NOT_A_DRAFT = "This post is no longer a draft, so its text can't be changed."
CANNOT_EDIT_WHILE_WRITING = "A draft is being written. Wait for it to finish before editing."
ALREADY_WRITING_A_DRAFT = "A draft is already being written."
EDITS_NEED_CONSENT = (
    "You've changed this text yourself, and writing again replaces your changes. "
    "Say you want that to go ahead."
)
TITLE_IS_EMPTY = "The title can't be empty."
TITLE_TOO_LONG = f"The title can be at most {TITLE_LIMIT} characters."
DESCRIPTION_TOO_LONG = f"The description can be at most {DESCRIPTION_LIMIT:,} characters."
DESCRIPTION_WITH_CREDITS_TOO_LONG = (
    f"The description and the credits line under it can be at most {DESCRIPTION_LIMIT:,} "
    "characters together."
)
ANGLE_BRACKETS_REFUSED = "The title and description can't contain < or >."
INVALID_EDIT_REQUEST = (
    "The change wasn't understood: the title and description are text, and privacy is "
    "public, unlisted or private."
)
INVALID_WRITE_AGAIN_REQUEST = (
    "Say whether to replace your edits: replace_my_edits is true or false."
)
INVALID_POST_TO_YOUTUBE_REQUEST = (
    "Posting needs the title, description, privacy and channel shown on screen."
)
CANNOT_POST_WHILE_WRITING = "A draft is being written. Wait for it to finish before posting."
ALREADY_POSTED_OR_POSTING = "This video is already on YouTube, or on its way there."
ANOTHER_CHANNEL_IS_CONNECTED = (
    "The connected channel has changed. Check the channel on the button, then press it again."
)

YOUTUBE_PLATFORM: Literal["youtube"] = "youtube"
_INVALID_BODY_SENTENCES: Mapping[str, str] = {
    "open": BOARD_ADDRESS_NEEDED,
    "edit": INVALID_EDIT_REQUEST,
    "write-again": INVALID_WRITE_AGAIN_REQUEST,
    "post-to-youtube": INVALID_POST_TO_YOUTUBE_REQUEST,
}
_POST_BUTTON_PATH = re.compile(r"^/briefs/[^/]+/post/(open|edit|write-again|post-to-youtube)$")


def plain_sentence_for_unreadable_post_request(path: str) -> str | None:
    """The sentence for a post button's body that can't be read, or ``None`` when ``path`` is
    not one of the post buttons."""
    found = _POST_BUTTON_PATH.match(path)
    return None if found is None else _INVALID_BODY_SENTENCES[found.group(1)]


class PostJobQueue(Protocol):
    """Where the routes queue draft jobs and uploads; the server's worker pool is behind it."""

    def is_accepting(self) -> bool:
        """False when the server is not running its pool (before start, after shutdown)."""
        ...

    def queue(self, brief_id: str) -> bool:
        """Queue the draft job of a post whose draft is ``writing``. False when the pool had
        been stopped, in which case nothing was queued."""
        ...

    def queue_upload(self, to_upload: PostToUpload) -> bool:
        """Queue the upload of a post marked ``posting``. False when the pool had been stopped,
        in which case nothing was queued."""
        ...


class OpenPostRequest(BaseModel):
    board_address: str


class OpenPostOut(BaseModel):
    """``ready``: the post is there, open the panel. ``login_needed``: open ``login_url``."""

    outcome: Literal["ready", "login_needed"]
    login_url: str | None


class EditPostRequest(BaseModel):
    title: str | None = None
    description: str | None = None
    privacy: PostPrivacy | None = None


class WriteAgainRequest(BaseModel):
    replace_my_edits: bool


class WriteAgainOut(BaseModel):
    draft_status: Literal["writing"]


class PostToYouTubeRequest(BaseModel):
    """What the owner saw on screen when they pressed the final button."""

    title: str
    description: str
    privacy: PostPrivacy
    channel_name: str
    board_address: str  # where Google's login returns to, if a new login is needed


class PostToYouTubeOut(BaseModel):
    """``posting``: the upload is on its way. ``login_needed``: open ``login_url``."""

    outcome: Literal["posting", "login_needed"]
    login_url: str | None


class PostOut(BaseModel):
    """The post as the review panel shows it."""

    status: PostStatus
    draft_status: PostDraftStatus
    draft_failure_reason: str | None
    title: str
    description: str
    credits_line: str | None
    privacy: PostPrivacy
    has_ai_content: bool
    edited_by_owner: bool
    numbers_to_check: list[str]  # only numbers still in the title or description
    channel_name: str | None  # the connected channel's handle, else its title
    # One of the three sentences that replace the final button, or None when it can be posted.
    cannot_post_reason: str | None
    posting_failure_reason: str | None  # why the last try to post failed
    youtube_address: str | None  # the video on YouTube, once posted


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
    """The sentence for an edit that breaks a limit, or ``None`` when it is fine. The
    description's limit counts the credits line and the blank line above it."""
    if request.title is not None:
        if not request.title.strip():
            return TITLE_IS_EMPTY
        if len(request.title) > TITLE_LIMIT:
            return TITLE_TOO_LONG
    if request.description is not None:
        room = DESCRIPTION_LIMIT
        if post.credits_line:
            room -= len(BLANK_LINE_BEFORE_CREDITS) + len(post.credits_line)
        if len(request.description) > room:
            return DESCRIPTION_WITH_CREDITS_TOO_LONG if post.credits_line else DESCRIPTION_TOO_LONG
    title, description = _text_after_edit(request, post)
    if any(mark in text for text in (title, description) for mark in "<>"):
        return ANGLE_BRACKETS_REFUSED
    return None


@dataclass(frozen=True)
class _PostRoutes:
    """What the five routes need, so each stays a few lines."""

    settings: Settings
    session_factory: SessionFactory
    google: ConnectedAccountsDependencies
    job_queue: PostJobQueue

    # --- Publish ---------------------------------------------------------------------------

    def open_post(self, brief_id: str, board_address: str) -> OpenPostOut:
        """Publish: refuse what can be refused, check the saved login, then make the post."""
        if not board_address_is_allowed(self.settings, board_address):
            raise HTTPException(status_code=400, detail=BOARD_ADDRESS_NOT_ALLOWED)
        finished_video = self._finished_video_or_refuse(brief_id)
        keys, addresses = require_youtube_keys_and_google_addresses(self.settings)
        if not self.job_queue.is_accepting():
            raise HTTPException(status_code=503, detail=SERVER_IS_STOPPING)
        login = self._check_login(keys, addresses)
        if isinstance(login, StoredLoginProblem):
            login_url = self._login_address_or_refuse(login, brief_id, board_address)
            return OpenPostOut(outcome="login_needed", login_url=login_url)
        del login  # only the upload needs the access token, and it asks for its own
        self._make_post_and_queue_its_first_draft(brief_id, finished_video)
        return OpenPostOut(outcome="ready", login_url=None)

    def _finished_video_or_refuse(self, brief_id: str) -> _FinishedVideoFacts:
        with self.session_factory() as session:
            stored_brief = get_stored_brief_document(session, brief_id)
            video = get_video_for_brief(session, brief_id)
        if stored_brief is None:
            raise HTTPException(status_code=404, detail=NOT_FOUND)
        if video is None or video.status != "ready":
            raise HTTPException(status_code=409, detail=NO_FINISHED_VIDEO)
        return _FinishedVideoFacts(topic=stored_brief.topic, video=video)

    def _check_login(
        self, keys: YouTubeKeys, addresses: GoogleAddresses
    ) -> StoredLoginWorks | StoredLoginProblem:
        return check_stored_login(
            keys,
            addresses,
            session_factory=self.session_factory,
            http_client=self.google.http_client,
            now=self.google.now,
        )

    def _login_address_or_refuse(
        self, problem: StoredLoginProblem, brief_id: str, board_address: str
    ) -> str:
        """Google's login address when a new login is what's needed; otherwise a refusal."""
        if problem is StoredLoginProblem.LOGIN_NEEDED:
            login = start_google_login(
                self.settings, self.google.login_attempts, board_address, brief_id
            )
            return login.login_url
        if problem is StoredLoginProblem.KEYS_REFUSED:
            raise HTTPException(status_code=503, detail=GOOGLE_REFUSES_THE_KEYS)
        raise HTTPException(status_code=503, detail=GOOGLE_UNREACHABLE)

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
        if self.job_queue.queue(brief_id):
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

    def _connected_channel_name(self) -> str | None:
        with self.session_factory() as session:
            account = get_connected_account(session, YOUTUBE_PLATFORM)
        return None if account is None else account.channel_handle or account.channel_title

    def _video_path(self, brief_id: str) -> Path | None:
        with self.session_factory() as session:
            video = get_video_for_brief(session, brief_id)
        return None if video is None or video.video_path is None else Path(video.video_path)

    def _post_out(self, post: PostRecord) -> PostOut:
        video_path = self._video_path(post.brief_id)
        return PostOut(
            status=post.status,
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
            channel_name=self._connected_channel_name(),
            cannot_post_reason=(
                FILE_MOVED_SENTENCE
                if video_path is None
                else reason_video_file_cannot_be_posted(video_path)
            ),
            posting_failure_reason=post.posting_failure_reason,
            youtube_address=(
                None if post.youtube_video_id is None else youtube_address_of(post.youtube_video_id)
            ),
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
        if outcome == "not_a_draft":
            raise HTTPException(status_code=409, detail=POST_IS_NOT_A_DRAFT)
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
        if outcome == "not_a_draft":
            raise HTTPException(status_code=409, detail=POST_IS_NOT_A_DRAFT)
        if outcome == "already_writing":
            raise HTTPException(status_code=409, detail=ALREADY_WRITING_A_DRAFT)
        if outcome == "owner_edits_need_consent":
            raise HTTPException(status_code=409, detail=EDITS_NEED_CONSENT)
        self._queue_draft_or_interrupt_it(brief_id)
        return WriteAgainOut(draft_status="writing")

    # --- post to YouTube -------------------------------------------------------------------

    def post_to_youtube(self, brief_id: str, request: PostToYouTubeRequest) -> PostToYouTubeOut:
        """The final button: check everything, then mark the post ``posting`` and queue its
        upload. Nothing reaches YouTube unless every check passes."""
        if not board_address_is_allowed(self.settings, request.board_address):
            raise HTTPException(status_code=400, detail=BOARD_ADDRESS_NOT_ALLOWED)
        video_path = self._postable_video_or_refuse(brief_id, request)
        keys, addresses = require_youtube_keys_and_google_addresses(self.settings)
        if not self.job_queue.is_accepting():
            raise HTTPException(status_code=503, detail=SERVER_IS_STOPPING)
        login = self._check_login(keys, addresses)
        if isinstance(login, StoredLoginProblem):
            login_url = self._login_address_or_refuse(login, brief_id, request.board_address)
            return PostToYouTubeOut(outcome="login_needed", login_url=login_url)
        if self._connected_channel_name() != request.channel_name:
            raise HTTPException(status_code=409, detail=ANOTHER_CHANNEL_IS_CONNECTED)
        approved_post = self._mark_posting_or_refuse(brief_id, request)
        to_upload = PostToUpload(approved_post, video_path, addresses, login.access_token)
        if not self.job_queue.queue_upload(to_upload):
            with self.session_factory() as session:
                record_posting_failure(session, brief_id, reason=SERVER_IS_STOPPING)
            raise HTTPException(status_code=503, detail=SERVER_IS_STOPPING)
        return PostToYouTubeOut(outcome="posting", login_url=None)

    def _postable_video_or_refuse(self, brief_id: str, request: PostToYouTubeRequest) -> Path:
        """The video's file, once the post, its text and the file are all fine to post."""
        post = self._post_or_refuse(brief_id)
        if post.status != "draft":
            raise HTTPException(status_code=409, detail=ALREADY_POSTED_OR_POSTING)
        text_on_screen = EditPostRequest(title=request.title, description=request.description)
        refusal = plain_sentence_for_refused_edit(text_on_screen, post)
        if refusal is not None:
            raise HTTPException(status_code=400, detail=refusal)
        video_path = self._video_path(brief_id)
        if video_path is None:
            raise HTTPException(status_code=409, detail=FILE_MOVED_SENTENCE)
        cannot_post_reason = reason_video_file_cannot_be_posted(video_path)
        if cannot_post_reason is not None:
            raise HTTPException(status_code=409, detail=cannot_post_reason)
        return video_path

    def _mark_posting_or_refuse(self, brief_id: str, request: PostToYouTubeRequest) -> PostRecord:
        """Only one of two presses at once gets past here."""
        with self.session_factory() as session:
            outcome = start_posting(
                session,
                brief_id,
                title=request.title,
                description=request.description,
                privacy=request.privacy,
            )
        if outcome == "no_such_post":
            raise HTTPException(status_code=404, detail=NO_POST_YET)
        if outcome == "not_a_draft":
            raise HTTPException(status_code=409, detail=ALREADY_POSTED_OR_POSTING)
        if outcome == "draft_being_written":
            raise HTTPException(status_code=409, detail=CANNOT_POST_WHILE_WRITING)
        return self._post_or_refuse(brief_id)


def add_post_routes(
    app: FastAPI,
    *,
    settings: Settings,
    session_factory: SessionFactory,
    google: ConnectedAccountsDependencies,
    job_queue: PostJobQueue,
) -> None:
    """Add the five post routes. They share the Connected accounts routes' login attempts, HTTP
    client and clock through ``google``. Plain ``def`` routes, so waiting on Google never blocks
    the server's event loop."""
    routes = _PostRoutes(settings, session_factory, google, job_queue)
    foreign_websites_refused = board_only_guard(settings)

    @app.post(
        "/briefs/{brief_id}/post/open",
        dependencies=foreign_websites_refused,
        response_model=OpenPostOut,
        responses={
            400: {"model": ErrorOut},
            403: {"model": ErrorOut},
            404: {"model": ErrorOut},
            409: {"model": ErrorOut},
            503: {"model": ErrorOut},
        },
    )
    def post_open(brief_id: str, request: OpenPostRequest) -> OpenPostOut:
        """Publish: make the video's post and queue its first draft, or give the Google login
        address when the saved login no longer works."""
        return routes.open_post(brief_id, request.board_address)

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
        "/briefs/{brief_id}/post/post-to-youtube",
        dependencies=foreign_websites_refused,
        status_code=202,
        response_model=PostToYouTubeOut,
        responses={
            400: {"model": ErrorOut},
            403: {"model": ErrorOut},
            404: {"model": ErrorOut},
            409: {"model": ErrorOut},
            503: {"model": ErrorOut},
        },
    )
    def post_post_to_youtube(brief_id: str, request: PostToYouTubeRequest) -> PostToYouTubeOut:
        """Upload the video to the connected channel with the text and privacy on screen, or
        give the Google login address when the saved login no longer works."""
        return routes.post_to_youtube(brief_id, request)
