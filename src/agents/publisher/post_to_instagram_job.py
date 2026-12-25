"""The job that puts one approved post on Instagram as a reel, and saves how it ended.

Publishing is the only step that makes anything public, so everything here protects it:

1. If an earlier try got as far as publishing (its ``instagram_container_id`` is still saved), ask
   Instagram about that container first. Published: save it as posted and send nothing. No clear
   answer: send nothing and say so. Not published is believed only when a second question half a
   minute later says the same, because a publish may still be going through.
2. Let Instagram download the full HD video from a link that works only meanwhile. When that
   doesn't work, whatever the reason, send a small copy instead; when Instagram loses it, a light
   copy, twice at most. Nothing is public yet.
3. Save the container's id, and publish, once, only when that was saved. Whatever the answer, and
   when the server stops, the id stays saved, so the next try starts at step 1.

Only the Instagram delivery is ever touched.
"""

import logging
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import httpx2

from agents.publisher.description_to_send import description_with_credits
from agents.publisher.instagram_account import InstagramAccount
from agents.publisher.instagram_addresses import InstagramAddresses
from agents.publisher.instagram_file import COPY_SIZES_IN_SENDING_ORDER, make_instagram_copy
from agents.publisher.instagram_upload import (
    InstagramLostTheFile,
    InstagramPostFailed,
    PreparedReel,
    PublishedReel,
    PublishedState,
    ReelToPost,
    ask_if_published,
    instagram_profile_address,
    prepare_reel,
    prepare_reel_from_link,
    publish_reel,
)
from agents.publisher.save_posting_result import save_posted, save_posting_failure
from agents.publisher.temporary_video_link import OpenVideoLink
from core.db.connection import SessionFactory
from core.db.post_deliveries_repo import (
    DeliveryRecord,
    PostingTry,
    forget_container,
    save_container_before_publishing,
)
from core.db.posts_repo import PostRecord

logger = logging.getLogger(__name__)

SECONDS_BEFORE_ASKING_AGAIN = 30.0

ASKS_INSTAGRAM_FIRST = "Press Post again: Simone asks Instagram first and won't post it twice."
STOPPED_BEFORE_PUBLISHING = (
    "Simone stopped before the video was on Instagram. Nothing was posted. You can try again."
)
STOPPED_WHILE_PUBLISHING = (
    f"Simone stopped while posting, so the video may already be posted. {ASKS_INSTAGRAM_FIRST}"
)
WENT_WRONG_BEFORE_PUBLISHING = "Something went wrong. Nothing was posted. You can try again."
WENT_WRONG_WHILE_PUBLISHING = (
    "Something went wrong while posting, so the video may already be posted. "
    f"{ASKS_INSTAGRAM_FIRST}"
)
COPY_FAILED_REASON = (
    "Simone couldn't get the video file ready for Instagram. Nothing was posted. You can try again."
)
EARLIER_TRY_UNKNOWN_REASON = (
    "Instagram couldn't say whether the earlier try was posted, so nothing was sent this time. "
    "Press Post again in a few minutes."
)
EARLIER_TRY_ON_ANOTHER_ACCOUNT_REASON = (
    "The earlier try may be posted on the Instagram account that was connected then, and Simone "
    "can't check it from this one. Nothing was sent this time. Put that account's "
    "INSTAGRAM_ACCESS_TOKEN back in .env, restart Simone, then press Post again."
)


@dataclass(frozen=True)
class InstagramPostingOrder:
    """One approved post, its video file, and the account whose name the owner saw."""

    post: PostRecord
    video_path: Path
    account: InstagramAccount
    addresses: InstagramAddresses
    access_token: str = field(repr=False)


@dataclass(frozen=True)
class _Posted:
    media_id: str | None  # not known when an earlier try turns out to be published
    address: str


@dataclass(frozen=True)
class _NotPosted:
    plain_reason: str


def reason_when_stopped(delivery: DeliveryRecord | None) -> str:
    """What to say when Simone stopped during a try. Nothing is public without a saved
    container."""
    has_saved_container = delivery is not None and delivery.instagram_container_id is not None
    return STOPPED_WHILE_PUBLISHING if has_saved_container else STOPPED_BEFORE_PUBLISHING


def post_to_instagram(
    posting_order: InstagramPostingOrder,
    *,
    session_factory: SessionFactory,
    http_client: httpx2.Client,
    open_video_link: OpenVideoLink,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Post the reel and save the result. Never raises."""
    posting_try = posting_order.post.posting_try_on("instagram")
    outcome = _InstagramJob(
        posting_order, posting_try, session_factory, http_client, open_video_link, sleep
    ).run()
    if isinstance(outcome, _Posted):
        save_posted(
            session_factory,
            posting_try,
            platform_post_id=outcome.media_id,
            address=outcome.address,
        )
    else:
        save_posting_failure(session_factory, posting_try, reason=outcome.plain_reason)


@dataclass(frozen=True)
class _InstagramJob:
    """One try, with what every step of it needs."""

    posting_order: InstagramPostingOrder
    posting_try: PostingTry
    session_factory: SessionFactory
    http_client: httpx2.Client
    open_video_link: OpenVideoLink
    sleep: Callable[[float], None]

    def run(self) -> _Posted | _NotPosted:
        """Everything before publishing can fail without this try making anything public."""
        try:
            settled_by_earlier_try = self._settle_earlier_try()
            if settled_by_earlier_try is not None:
                return settled_by_earlier_try
            prepared = self._prepare()
            if isinstance(prepared, _NotPosted):
                return prepared
            if not self._save_container(prepared.container_id):
                logger.error("Instagram: the container id couldn't be saved, so it isn't published")
                return _NotPosted(WENT_WRONG_BEFORE_PUBLISHING)
        except Exception as error:
            self._log_unexpected(error)
            return _NotPosted(WENT_WRONG_BEFORE_PUBLISHING)
        return self._publish(prepared.container_id)

    def _log_unexpected(self, error: Exception) -> None:
        # Only the kind of error is logged: its text could hold the token or an upload address.
        logger.error(
            "posting brief %s to Instagram ended unexpectedly (%s)",
            self.posting_try.brief_id,
            type(error).__name__,
        )

    # --- 1. an earlier try that got as far as publishing -------------------------------------

    def _settle_earlier_try(self) -> _Posted | _NotPosted | None:
        """How this try ends because of an earlier one, or None when the video can be sent."""
        delivery = self.posting_order.post.delivery_on("instagram")
        if delivery is None or delivery.instagram_container_id is None:
            return None
        if delivery.instagram_container_account_id != self.posting_order.account.account_id:
            return _NotPosted(EARLIER_TRY_ON_ANOTHER_ACCOUNT_REASON)
        state = self._ask_until_sure(delivery.instagram_container_id)
        if state == "published":
            return _Posted(None, instagram_profile_address(self.posting_order.account.username))
        if state == "unknown":
            return _NotPosted(EARLIER_TRY_UNKNOWN_REASON)
        with self.session_factory() as session:
            was_forgotten = forget_container(session, self.posting_try)
        return None if was_forgotten else _NotPosted(WENT_WRONG_BEFORE_PUBLISHING)

    def _ask_until_sure(self, instagram_container_id: str) -> PublishedState:
        first_state = self._ask(instagram_container_id)
        if first_state != "not_published":
            return first_state
        self.sleep(SECONDS_BEFORE_ASKING_AGAIN)
        return self._ask(instagram_container_id)

    def _ask(self, instagram_container_id: str) -> PublishedState:
        try:
            return ask_if_published(
                instagram_container_id,
                addresses=self.posting_order.addresses,
                access_token=self.posting_order.access_token,
                http_client=self.http_client,
            )
        except Exception as error:
            self._log_unexpected(error)
            return "unknown"

    # --- 2. get the reel ready ---------------------------------------------------------------

    def _prepare(self) -> PreparedReel | _NotPosted:
        """Full HD by link first, else a smaller copy."""
        return self._prepare_full_hd_by_link() or self._prepare_smaller_copy()

    def _prepare_full_hd_by_link(self) -> PreparedReel | None:
        """None whenever it doesn't work out: nothing is public, so a smaller copy can be sent. A
        problem that isn't about the link, such as a refused token, comes back then."""
        try:
            with self.open_video_link(self.posting_order.video_path) as video_link:
                if video_link is None:
                    return None
                prepared = prepare_reel_from_link(
                    self._reel(self.posting_order.video_path),
                    video_link,
                    account=self.posting_order.account,
                    addresses=self.posting_order.addresses,
                    access_token=self.posting_order.access_token,
                    http_client=self.http_client,
                    sleep=self.sleep,
                )
        except Exception as error:
            self._log_unexpected(error)
            return None
        if isinstance(prepared, PreparedReel):
            return prepared
        logger.warning("Instagram couldn't use the link, so a smaller copy is sent")
        return None

    def _prepare_smaller_copy(self) -> PreparedReel | _NotPosted:
        """The copies live in a folder of their own that is removed whatever happens."""
        with tempfile.TemporaryDirectory(
            prefix="simone-instagram-", ignore_cleanup_errors=True
        ) as folder:
            prepared = self._send_copies_until_one_arrives(Path(folder))
        return prepared if isinstance(prepared, PreparedReel) else _NotPosted(prepared.plain_reason)

    def _send_copies_until_one_arrives(
        self, folder: Path
    ) -> PreparedReel | InstagramPostFailed | InstagramLostTheFile:
        """Only a lost file is sent again, as a new upload. Any other ending is final."""
        prepared: PreparedReel | InstagramPostFailed | InstagramLostTheFile
        for size in COPY_SIZES_IN_SENDING_ORDER:
            copy_path = make_instagram_copy(self.posting_order.video_path, folder, size)
            if copy_path is None:
                return InstagramPostFailed(COPY_FAILED_REASON)
            prepared = self._send(copy_path)
            if not isinstance(prepared, InstagramLostTheFile):
                return prepared
            logger.warning(
                "Instagram lost the copy that is %d wide (at most %d bytes)",
                size.width,
                size.most_bytes,
            )
        return prepared

    def _reel(self, video_path: Path) -> ReelToPost:
        post = self.posting_order.post
        return ReelToPost(
            video_path=video_path,
            caption=description_with_credits(post.description, post.credits_line),
            has_ai_content=post.has_ai_content,
        )

    def _send(self, copy_path: Path) -> PreparedReel | InstagramPostFailed | InstagramLostTheFile:
        return prepare_reel(
            self._reel(copy_path),
            account=self.posting_order.account,
            addresses=self.posting_order.addresses,
            access_token=self.posting_order.access_token,
            http_client=self.http_client,
            sleep=self.sleep,
        )

    # --- 3. publish it -----------------------------------------------------------------------

    def _save_container(self, container_id: str) -> bool:
        with self.session_factory() as session:
            return save_container_before_publishing(
                session,
                self.posting_try,
                instagram_container_id=container_id,
                instagram_container_account_id=self.posting_order.account.account_id,
            )

    def _publish(self, container_id: str) -> _Posted | _NotPosted:
        """From here on, only a refusal Simone knows means nothing is public."""
        try:
            result = publish_reel(
                container_id,
                account=self.posting_order.account,
                addresses=self.posting_order.addresses,
                access_token=self.posting_order.access_token,
                http_client=self.http_client,
            )
        except Exception as error:
            self._log_unexpected(error)
            return _NotPosted(WENT_WRONG_WHILE_PUBLISHING)
        if isinstance(result, PublishedReel):
            return _Posted(result.media_id, result.address)
        return _NotPosted(result.plain_reason)
