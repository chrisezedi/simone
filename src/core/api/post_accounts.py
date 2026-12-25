"""Where a post can go: each platform's account, whether it is connected, how sending the post
there went, and why it can't be sent there now. The review panel's "Where to post" list.

Send (``send_post``) uses the same account names and file reasons, so what the owner sees and what
is checked can never differ.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from agents.publisher.instagram_account import InstagramAccount
from agents.publisher.instagram_connection import (
    SENTENCE_FOR_NO_ACCOUNT,
    InstagramConnection,
)
from agents.publisher.postable_file_check import (
    FILE_MOVED_SENTENCE,
    reason_video_cannot_be_a_short,
    reason_video_file_cannot_be_read,
)
from core.api.connected_accounts_routes import (
    missing_youtube_settings,
    youtube_account_state,
)
from core.config import Settings
from core.db.connected_accounts_repo import ConnectedAccount, get_connected_account
from core.db.connection import SessionFactory
from core.db.post_deliveries_repo import PLATFORMS_IN_ORDER, DeliveryStatus, PostPlatform
from core.db.posts_repo import PostRecord

CONNECT_YOUTUBE_FIRST = "Connect it on the Connected accounts page."
LOGIN_COMES_WITH_POST = "You'll log in to Google when you press Post."


class PostAccountOut(BaseModel):
    """One platform in the "Where to post" list. ``connection_status`` means:

    - ``connected``: it can be ticked.
    - ``login_ran_out``: it can be ticked too; Post goes to Google's login first.
    - ``not_connected``: no tick box; ``connection_problem`` says what to do.
    """

    platform: PostPlatform
    account_name: str | None  # as shown on screen, and as Send wants it back
    connection_status: Literal["connected", "login_ran_out", "not_connected"]
    connection_problem: str | None  # None when connected
    delivery_status: Literal["not_posted"] | DeliveryStatus
    address: str | None  # the video there, once posted
    # why the last try failed, and to check the channel when an earlier one may have worked
    failure_reason: str | None
    # A try may have worked, and only the owner can find out: comes back unticked, also after later
    # tries, until one ends posted.
    may_already_be_posted: bool
    cannot_post_reason: str | None  # what is wrong with the video file for this platform


@dataclass(frozen=True)
class _Connection:
    account_name: str | None
    state: Literal["connected", "login_ran_out", "not_connected"]
    problem: str | None


def youtube_account_name(account: ConnectedAccount | None) -> str | None:
    """The channel's handle, or its title when it has none."""
    return None if account is None else account.channel_handle or account.channel_title


def instagram_account_name(account: InstagramAccount) -> str:
    """Written like a YouTube handle, with the ``@``."""
    return f"@{account.username}"


def reason_video_cannot_go_to(platform: PostPlatform, video_path: Path | None) -> str | None:
    """What is wrong with the video's file for one platform. Only YouTube minds its shape and
    length."""
    if video_path is None:
        return FILE_MOVED_SENTENCE
    if platform == "youtube":
        return reason_video_cannot_be_a_short(video_path)
    return reason_video_file_cannot_be_read(video_path)


@dataclass(frozen=True)
class PostAccountsReader:
    """Reads the list. No database session is open while Instagram is asked."""

    settings: Settings
    session_factory: SessionFactory
    instagram: InstagramConnection
    now: Callable[[], datetime]

    def accounts_of(self, post: PostRecord, video_path: Path | None) -> list[PostAccountOut]:
        connections = {
            "youtube": self._youtube_connection(),
            "instagram": self._instagram_connection(),
        }
        return [
            _account_out(platform, connections[platform], post, video_path)
            for platform in PLATFORMS_IN_ORDER
        ]

    def _youtube_connection(self) -> _Connection:
        with self.session_factory() as session:
            account = get_connected_account(session, "youtube")
        name = youtube_account_name(account)
        state = youtube_account_state(self.settings, account, self.now())
        if state == "keys_missing":
            missing = " and ".join(missing_youtube_settings(self.settings))
            return _Connection(
                name, "not_connected", f"Add {missing} to .env, then restart Simone."
            )
        if state == "not_connected":
            return _Connection(name, "not_connected", CONNECT_YOUTUBE_FIRST)
        if state == "login_ran_out":
            return _Connection(name, "login_ran_out", LOGIN_COMES_WITH_POST)
        return _Connection(name, "connected", None)

    def _instagram_connection(self) -> _Connection:
        account = self.instagram.read()
        if isinstance(account, InstagramAccount):
            return _Connection(instagram_account_name(account), "connected", None)
        return _Connection(None, "not_connected", SENTENCE_FOR_NO_ACCOUNT[account])


def _account_out(
    platform: PostPlatform, connection: _Connection, post: PostRecord, video_path: Path | None
) -> PostAccountOut:
    delivery = post.delivery_on(platform)
    return PostAccountOut(
        platform=platform,
        account_name=connection.account_name,
        connection_status=connection.state,
        connection_problem=connection.problem,
        delivery_status="not_posted" if delivery is None else delivery.status,
        address=None if delivery is None else delivery.address,
        failure_reason=None if delivery is None else delivery.failure_reason,
        may_already_be_posted=delivery is not None and delivery.may_already_be_posted,
        cannot_post_reason=reason_video_cannot_go_to(platform, video_path),
    )
