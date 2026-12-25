"""The Post button: send one post to every ticked account, or to none.

Everything that can be checked for every ticked account is checked before anything starts. Then
one transaction starts a try on each ticked platform, and each gets its own job, so one failing
never stops or changes the other. A YouTube login that no longer works posts nothing anywhere: the
reply is Google's login address, and the owner presses Post again afterwards.
"""

from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal, Protocol

from fastapi import HTTPException
from pydantic import AfterValidator, BaseModel, Field

from agents.publisher.google_addresses import GoogleAddresses
from agents.publisher.instagram_account import InstagramAccount
from agents.publisher.instagram_connection import (
    SENTENCE_FOR_NO_ACCOUNT,
    InstagramAccess,
    InstagramConnection,
    WhyInstagramUnavailable,
)
from agents.publisher.post_to_instagram_job import InstagramPostingOrder
from agents.publisher.post_to_youtube_job import YouTubePostingOrder, reason_with_earlier_warning
from agents.publisher.save_posting_result import save_posting_failure
from agents.publisher.stored_login_check import (
    StoredLoginProblem,
    StoredLoginWorks,
    check_stored_login,
)
from core.api.connected_accounts_routes import (
    BOARD_ADDRESS_NOT_ALLOWED,
    ConnectedAccountsDependencies,
    board_address_is_allowed,
    require_youtube_keys_and_google_addresses,
    start_google_login,
)
from core.api.post_accounts import (
    instagram_account_name,
    reason_video_cannot_go_to,
    youtube_account_name,
)
from core.api.post_text_limits import sentence_for_text_to_post
from core.config import Settings
from core.db.connected_accounts_repo import get_connected_account
from core.db.connection import SessionFactory
from core.db.post_deliveries_repo import PLATFORMS_IN_ORDER, PostPlatform
from core.db.posts_repo import (
    PlatformAlreadyTaken,
    PostPrivacy,
    PostRecord,
    get_post_for_brief,
    start_posting,
)
from core.db.videos_repo import get_video_for_brief

NO_POST_YET = "This video has no post yet."
SERVER_IS_STOPPING = "The server is shutting down. Try again once it is back."
GOOGLE_UNREACHABLE = "Couldn't reach Google. Check your internet and try again."
GOOGLE_REFUSES_THE_KEYS = "Google didn't accept the YouTube keys in .env"
INVALID_SEND_REQUEST = (
    "Posting needs the title, description, privacy and at least one ticked account, as shown on "
    "screen."
)
CANNOT_POST_WHILE_WRITING = "A draft is being written. Wait for it to finish before posting."
PLATFORM_NAMES: dict[PostPlatform, str] = {"youtube": "YouTube", "instagram": "Instagram"}


def already_there_sentence(platform: PostPlatform) -> str:
    return (
        f"This video is already on {PLATFORM_NAMES[platform]}, or on its way there. "
        "Nothing new was sent."
    )


def account_changed_sentence(platform: PostPlatform) -> str:
    return (
        f"The connected {PLATFORM_NAMES[platform]} account has changed. Nothing was sent. "
        "Check the account names, then press Post again."
    )


class TickedAccount(BaseModel):
    platform: PostPlatform
    account_name: str  # as shown on screen


def _refuse_repeated_platforms(accounts: list[TickedAccount]) -> list[TickedAccount]:
    if len({account.platform for account in accounts}) != len(accounts):
        raise ValueError("each platform can be ticked only once")
    return accounts


class SendPostRequest(BaseModel):
    """What the owner saw on screen when they pressed Post."""

    title: str  # may be empty when YouTube isn't ticked
    description: str
    privacy: PostPrivacy  # for YouTube; Instagram posts are always public
    accounts: Annotated[
        list[TickedAccount], Field(min_length=1), AfterValidator(_refuse_repeated_platforms)
    ]
    board_address: str  # where Google's login returns to, if a new login is needed


class SendPostOut(BaseModel):
    """``posting``: it is on its way to every ticked account. ``login_needed``: nothing was sent
    anywhere; open ``login_url``."""

    outcome: Literal["posting", "login_needed"]
    login_url: str | None


class PostingQueue(Protocol):
    """Where the posting jobs are queued; the server's worker pool is behind it. ``False`` means
    the pool had been stopped and nothing was queued."""

    def is_accepting(self) -> bool: ...

    def queue_youtube(self, posting_order: YouTubePostingOrder) -> bool: ...

    def queue_instagram(self, posting_order: InstagramPostingOrder) -> bool: ...


@dataclass(frozen=True)
class _LoginNeeded:
    login_url: str


@dataclass(frozen=True)
class _ReadyForYouTube:
    addresses: GoogleAddresses
    login: StoredLoginWorks


@dataclass(frozen=True)
class _ReadyForInstagram:
    access: InstagramAccess
    account: InstagramAccount


@dataclass(frozen=True)
class PostSender:
    """The Post button's checks, start and queueing, one step each."""

    settings: Settings
    session_factory: SessionFactory
    account_dependencies: ConnectedAccountsDependencies
    instagram: InstagramConnection
    queue: PostingQueue

    def send(self, brief_id: str, request: SendPostRequest) -> SendPostOut:
        """Check everything, then start and queue every ticked platform."""
        if not board_address_is_allowed(self.settings, request.board_address):
            raise HTTPException(status_code=400, detail=BOARD_ADDRESS_NOT_ALLOWED)
        account_name_by_platform = {
            account.platform: account.account_name for account in request.accounts
        }
        ticked_platforms = account_name_by_platform.keys()
        video_path = self._postable_video_or_refuse(brief_id, request, ticked_platforms)
        if not self.queue.is_accepting():
            raise HTTPException(status_code=503, detail=SERVER_IS_STOPPING)
        for_instagram: _ReadyForInstagram | None = None
        for_youtube: _ReadyForYouTube | None = None
        if "instagram" in ticked_platforms:  # first, so nobody logs in to Google only to be refused
            for_instagram = self._instagram_or_refuse(account_name_by_platform["instagram"])
        if "youtube" in ticked_platforms:
            youtube = self._youtube_or_refuse(
                brief_id, request, account_name_by_platform["youtube"]
            )
            if isinstance(youtube, _LoginNeeded):
                return SendPostOut(outcome="login_needed", login_url=youtube.login_url)
            for_youtube = youtube
        post = self._start_or_refuse(brief_id, request, ticked_platforms)
        self._queue_each_platform(post, video_path, for_youtube, for_instagram)
        return SendPostOut(outcome="posting", login_url=None)

    # --- the checks: nothing is sent or changed until all of them pass -------------------------

    def _postable_video_or_refuse(
        self, brief_id: str, request: SendPostRequest, ticked_platforms: Collection[PostPlatform]
    ) -> Path:
        """The video's file, once the post, its text and the file suit every ticked platform."""
        with self.session_factory() as session:
            post = get_post_for_brief(session, brief_id)
            video = get_video_for_brief(session, brief_id)
        if post is None:
            raise HTTPException(status_code=404, detail=NO_POST_YET)
        _refuse_if_already_there(post, ticked_platforms)
        if post.draft_status == "writing":
            raise HTTPException(status_code=409, detail=CANNOT_POST_WHILE_WRITING)
        text_refusal = sentence_for_text_to_post(
            request.title, request.description, post.credits_line, ticked_platforms
        )
        if text_refusal is not None:
            raise HTTPException(status_code=400, detail=text_refusal)
        stored_path = None if video is None else video.video_path
        return _file_for_every_platform_or_refuse(stored_path, ticked_platforms)

    def _instagram_or_refuse(self, name_on_screen: str) -> _ReadyForInstagram:
        access = self.instagram.access
        account = self.instagram.read_fresh()
        if isinstance(access, WhyInstagramUnavailable):
            raise HTTPException(status_code=409, detail=SENTENCE_FOR_NO_ACCOUNT[access])
        if isinstance(account, WhyInstagramUnavailable):
            status_code = 503 if account is WhyInstagramUnavailable.UNREACHABLE else 409
            raise HTTPException(status_code=status_code, detail=SENTENCE_FOR_NO_ACCOUNT[account])
        if instagram_account_name(account) != name_on_screen:
            raise HTTPException(status_code=409, detail=account_changed_sentence("instagram"))
        return _ReadyForInstagram(access, account)

    def _youtube_or_refuse(
        self, brief_id: str, request: SendPostRequest, name_on_screen: str
    ) -> _ReadyForYouTube | _LoginNeeded:
        keys, addresses = require_youtube_keys_and_google_addresses(self.settings)
        login = check_stored_login(
            keys,
            addresses,
            session_factory=self.session_factory,
            http_client=self.account_dependencies.google_http_client,
            now=self.account_dependencies.now,
        )
        if isinstance(login, StoredLoginProblem):
            return self._login_address_or_refuse(login, brief_id, request.board_address)
        with self.session_factory() as session:
            account = get_connected_account(session, "youtube")
        if youtube_account_name(account) != name_on_screen:
            raise HTTPException(status_code=409, detail=account_changed_sentence("youtube"))
        return _ReadyForYouTube(addresses, login)

    def _login_address_or_refuse(
        self, problem: StoredLoginProblem, brief_id: str, board_address: str
    ) -> _LoginNeeded:
        """Google's login address when a new login is what's needed; otherwise a refusal."""
        if problem is StoredLoginProblem.LOGIN_NEEDED:
            login = start_google_login(
                self.settings, self.account_dependencies.login_attempts, board_address, brief_id
            )
            return _LoginNeeded(login.login_url)
        if problem is StoredLoginProblem.KEYS_REFUSED:
            raise HTTPException(status_code=503, detail=GOOGLE_REFUSES_THE_KEYS)
        raise HTTPException(status_code=503, detail=GOOGLE_UNREACHABLE)

    # --- starting ----------------------------------------------------------------------------

    def _start_or_refuse(
        self, brief_id: str, request: SendPostRequest, ticked_platforms: Collection[PostPlatform]
    ) -> PostRecord:
        """Only one of two presses at once gets past here."""
        with self.session_factory() as session:
            started = start_posting(
                session,
                brief_id,
                platforms=[
                    platform for platform in PLATFORMS_IN_ORDER if platform in ticked_platforms
                ],
                title=request.title,
                description=request.description,
                privacy=request.privacy,
            )
        if isinstance(started, PostRecord):
            return started
        if isinstance(started, PlatformAlreadyTaken):
            raise HTTPException(status_code=409, detail=already_there_sentence(started.platform))
        if started == "draft_being_written":
            raise HTTPException(status_code=409, detail=CANNOT_POST_WHILE_WRITING)
        raise HTTPException(status_code=404, detail=NO_POST_YET)

    def _queue_each_platform(
        self,
        post: PostRecord,
        video_path: Path,
        for_youtube: _ReadyForYouTube | None,
        for_instagram: _ReadyForInstagram | None,
    ) -> None:
        """Queue one job per platform. One that can't be queued fails alone; the request is
        refused only when none could be queued."""
        was_queued: dict[PostPlatform, bool] = {}
        if for_youtube is not None:
            was_queued["youtube"] = self.queue.queue_youtube(
                YouTubePostingOrder(
                    post, video_path, for_youtube.addresses, for_youtube.login.access_token
                )
            )
        if for_instagram is not None:
            access = for_instagram.access
            was_queued["instagram"] = self.queue.queue_instagram(
                InstagramPostingOrder(
                    post, video_path, for_instagram.account, access.addresses, access.access_token
                )
            )
        for platform, queued in was_queued.items():
            if not queued:
                save_posting_failure(
                    self.session_factory,
                    post.posting_try_on(platform),
                    reason=reason_with_earlier_warning(
                        post.delivery_on(platform), SERVER_IS_STOPPING
                    ),
                )
        if not any(was_queued.values()):
            raise HTTPException(status_code=503, detail=SERVER_IS_STOPPING)


def _refuse_if_already_there(post: PostRecord, ticked_platforms: Collection[PostPlatform]) -> None:
    for delivery in post.deliveries:
        if delivery.platform in ticked_platforms and delivery.status != "failed":
            raise HTTPException(status_code=409, detail=already_there_sentence(delivery.platform))


def _file_for_every_platform_or_refuse(
    stored_path: str | None, ticked_platforms: Collection[PostPlatform]
) -> Path:
    video_path = None if stored_path is None else Path(stored_path)
    for platform in PLATFORMS_IN_ORDER:
        reason = (
            reason_video_cannot_go_to(platform, video_path)
            if platform in ticked_platforms
            else None
        )
        if reason is not None:
            raise HTTPException(status_code=409, detail=reason)
    if video_path is None:  # only narrows the type: no path was refused above
        raise HTTPException(status_code=409, detail=reason_video_cannot_go_to("instagram", None))
    return video_path
