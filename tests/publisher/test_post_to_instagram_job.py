"""The Instagram job against the pretend Instagram and the real test database. Above all: never two
reels from one video, whatever goes wrong."""

import logging
import tempfile
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path

import httpx2
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlmodel import Session

from agents.publisher import instagram_file, post_to_instagram_job
from agents.publisher.instagram_account import InstagramAccount
from agents.publisher.instagram_addresses import REAL_INSTAGRAM_ADDRESSES
from agents.publisher.instagram_upload import (
    DAILY_LIMIT_REASON,
    DOWNLOAD_FAILED_REASON,
    PUBLISH_ANSWER_LOST_REASON,
    UNREACHABLE_REASON,
    PublishedReel,
)
from agents.publisher.post_to_instagram_job import (
    COPY_FAILED_REASON,
    EARLIER_TRY_ON_ANOTHER_ACCOUNT_REASON,
    EARLIER_TRY_UNKNOWN_REASON,
    MOST_DOWNLOAD_TRIES,
    NO_LINK_REASON,
    SECONDS_BEFORE_ASKING_AGAIN,
    WENT_WRONG_BEFORE_PUBLISHING,
    WENT_WRONG_WHILE_PUBLISHING,
    InstagramPostingOrder,
    post_to_instagram,
)
from agents.publisher.temporary_video_link import OpenVideoLink, open_link_on_this_computer
from agents.video.media_checks import probe_media
from core.db.connection import session_factory
from core.db.post_deliveries_repo import (
    DeliveryRecord,
    record_posting_failure,
    save_container_before_publishing,
)
from core.db.posts_repo import PostRecord
from tests.api.test_connected_accounts_api import WatchedInstagramTransport
from tests.api.test_post_routes_api import make_media_file
from tests.db.test_posts_repo import finish_first_draft, make_post, post_of, start_on
from tests.pretend_instagram.pretend_server import (
    PRETEND_ACCOUNT_ID,
    PRETEND_USERNAME,
    create_pretend_instagram,
)

PROFILE = f"https://www.instagram.com/{PRETEND_USERNAME}/"
GRAPH = {"Authorization": "Bearer t"}


@contextmanager
def no_link(video_path: Path) -> Iterator[str | None]:
    yield None


class InstagramJobHarness:
    def __init__(self, session: Session, engine: sa.Engine, video_path: Path) -> None:
        self.session = session
        self.engine = engine
        self.video_path = video_path
        self.pretend = TestClient(create_pretend_instagram())
        self.transport = WatchedInstagramTransport(self.pretend)
        self.open_video_link: OpenVideoLink = open_link_on_this_computer
        self.waits: list[float] = []
        self.on_wait: Callable[[float], None] = lambda seconds: None
        self.brief_id = make_post(session, credits_line="Photos credited.", has_ai_content=True)
        finish_first_draft(session, self.brief_id)

    def start(self) -> PostRecord:
        self.session.rollback()
        return start_on(self.session, self.brief_id, "instagram")

    def run(self, post: PostRecord, *, account_id: str = PRETEND_ACCOUNT_ID) -> DeliveryRecord:
        post_to_instagram(
            InstagramPostingOrder(
                post=post,
                video_path=self.video_path,
                account=InstagramAccount(account_id, PRETEND_USERNAME),
                addresses=REAL_INSTAGRAM_ADDRESSES,
                access_token="secret-token",
            ),
            session_factory=session_factory(self.engine),
            http_client=httpx2.Client(transport=self.transport),
            open_video_link=self.open_video_link,
            sleep=self._wait,
        )
        return self.delivery()

    def _wait(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.on_wait(seconds)

    def delivery(self) -> DeliveryRecord:
        self.session.rollback()
        delivery = post_of(self.session, self.brief_id).delivery_on("instagram")
        assert delivery is not None
        return delivery

    def published(self) -> list[dict[str, object]]:
        posts: list[dict[str, object]] = self.pretend.get("/pretend/posts").json()
        return posts

    def make_ready_container(self) -> str:
        """A container that is FINISHED but not published."""
        with open_link_on_this_computer(self.video_path) as video_link:
            form = {"media_type": "REELS", "video_url": str(video_link), "caption": "earlier"}
            created = self.pretend.post(
                f"/v27.0/{PRETEND_ACCOUNT_ID}/media", data=form, headers=GRAPH
            ).json()
        return str(created["id"])

    def publish_container(self, container_id: str) -> None:
        reply = self.pretend.post(
            f"/v27.0/{PRETEND_ACCOUNT_ID}/media_publish",
            data={"creation_id": container_id},
            headers=GRAPH,
        )
        assert reply.status_code == 200

    def end_a_try_unclearly(self, instagram_container_id: str) -> None:
        """An earlier try whose publish may or may not have worked."""
        earlier_try = self.start().posting_try_on("instagram")
        assert save_container_before_publishing(
            self.session,
            earlier_try,
            instagram_container_id=instagram_container_id,
            instagram_container_account_id=PRETEND_ACCOUNT_ID,
        )
        record_posting_failure(self.session, earlier_try, reason="Lost")


@pytest.fixture(scope="module")
def small_video(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_media_file(tmp_path_factory.mktemp("reel"), "small.mp4", "90x160")


@pytest.fixture
def job(session: Session, migrated_engine: sa.Engine, small_video: Path) -> InstagramJobHarness:
    return InstagramJobHarness(session, migrated_engine, small_video)


# --- one press, one reel -----------------------------------------------------------------------


def test_the_reel_is_posted_once_with_the_credits_and_the_delivery_gets_its_link(
    job: InstagramJobHarness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    container_ids_at_publish: list[str | None] = []

    def look_at_the_delivery(path: str) -> None:
        if path.endswith("/media_publish"):
            container_ids_at_publish.append(job.delivery().instagram_container_id)

    job.transport.before_request = look_at_the_delivery

    delivery = job.run(job.start())

    (reel,) = job.published()
    assert reel["caption"] == "D\n\nPhotos credited."
    assert reel["is_ai_generated"] is True
    assert (delivery.status, delivery.address) == ("posted", reel["address"])
    assert delivery.platform_post_id is not None
    assert container_ids_at_publish == [
        delivery.instagram_container_id
    ]  # saved before anything was public
    assert delivery.instagram_container_account_id == PRETEND_ACCOUNT_ID
    assert list(tmp_path.iterdir()) == []  # the copy is gone


def test_a_youtube_delivery_of_the_same_post_is_never_touched(job: InstagramJobHarness) -> None:
    post = start_on(job.session, job.brief_id, "youtube", "instagram")
    before = post.delivery_on("youtube")

    assert job.run(post).status == "posted"

    assert post_of(job.session, job.brief_id).delivery_on("youtube") == before


# --- the full HD video, by link ----------------------------------------------------------------


def test_instagram_downloads_the_full_hd_video_itself(
    job: InstagramJobHarness,
) -> None:
    delivery = job.run(job.start())

    (reel,) = job.published()
    assert reel["received_bytes"] == job.video_path.stat().st_size
    assert (reel["caption"], reel["is_ai_generated"]) == ("D\n\nPhotos credited.", True)
    assert (delivery.status, delivery.address) == ("posted", reel["address"])


def test_the_link_is_closed_before_the_reel_is_published(job: InstagramJobHarness) -> None:
    events: list[str] = []

    @contextmanager
    def watched_link(video_path: Path) -> Iterator[str | None]:
        with open_link_on_this_computer(video_path) as link:
            yield link
        events.append("closed")

    def notice_publishing(path: str) -> None:
        if path.endswith("/media_publish"):
            events.append("published")

    job.open_video_link = watched_link
    job.transport.before_request = notice_publishing
    job.run(job.start())
    assert events == ["closed", "published"]


# --- a lost publish answer ---------------------------------------------------------------------


def test_after_a_lost_answer_the_next_try_finds_the_reel_and_sends_nothing(
    job: InstagramJobHarness,
) -> None:
    job.pretend.post("/pretend/next-publish-answer-is-lost")
    lost = job.run(job.start())
    assert (lost.status, lost.failure_reason) == ("failed", PUBLISH_ANSWER_LOST_REASON)
    assert lost.instagram_container_id is not None
    assert lost.may_already_be_posted is False  # Simone finds out by itself: keep it ticked
    job.transport.paths.clear()

    found = job.run(job.start())

    assert (found.status, found.address, found.platform_post_id) == ("posted", PROFILE, None)
    assert job.transport.paths == [f"/v27.0/{lost.instagram_container_id}"]
    assert len(job.published()) == 1


def test_not_published_is_asked_twice_half_a_minute_apart_before_posting(
    job: InstagramJobHarness,
) -> None:
    container_id = job.make_ready_container()
    job.end_a_try_unclearly(container_id)

    delivery = job.run(job.start())

    assert job.waits[0] == SECONDS_BEFORE_ASKING_AGAIN == 30
    assert job.transport.paths[:2] == [f"/v27.0/{container_id}"] * 2
    assert delivery.status == "posted"
    assert delivery.instagram_container_id != container_id
    assert len(job.published()) == 1


def test_a_publish_that_goes_through_between_the_two_questions_is_found(
    job: InstagramJobHarness,
) -> None:
    container_id = job.make_ready_container()
    job.end_a_try_unclearly(container_id)
    job.on_wait = lambda seconds: job.publish_container(container_id)

    delivery = job.run(job.start())

    assert (delivery.status, delivery.address) == ("posted", PROFILE)
    assert len(job.published()) == 1


def test_an_unknown_container_asked_about_twice_counts_as_not_published(
    job: InstagramJobHarness,
) -> None:
    job.end_a_try_unclearly("999")
    assert job.run(job.start()).status == "posted"
    assert job.transport.paths[:2] == ["/v27.0/999"] * 2
    assert len(job.published()) == 1


def test_an_unknown_error_to_publishing_is_not_believed_and_the_next_try_finds_the_reel(
    job: InstagramJobHarness,
) -> None:
    job.pretend.post("/pretend/next-publish-answers-unknown-error")
    unclear = job.run(job.start())
    assert (unclear.status, unclear.failure_reason) == ("failed", PUBLISH_ANSWER_LOST_REASON)
    assert unclear.instagram_container_id is not None
    job.transport.paths.clear()

    found = job.run(job.start())

    assert (found.status, found.address) == ("posted", PROFILE)
    assert job.transport.paths == [f"/v27.0/{unclear.instagram_container_id}"]
    assert len(job.published()) == 1


@pytest.mark.parametrize("fails_at_question", [1, 2])
@pytest.mark.parametrize("error", [httpx2.ReadError("gone"), RuntimeError("odd")])
def test_without_a_clear_answer_nothing_is_sent_and_the_next_try_asks_again(
    job: InstagramJobHarness, fails_at_question: int, error: Exception
) -> None:
    container_id = job.make_ready_container()
    job.end_a_try_unclearly(container_id)

    def fail_at_that_question(path: str) -> None:
        if len(job.transport.paths) == fails_at_question:
            raise error

    job.transport.before_request = fail_at_that_question

    delivery = job.run(job.start())

    assert (delivery.status, delivery.failure_reason) == ("failed", EARLIER_TRY_UNKNOWN_REASON)
    assert delivery.instagram_container_id == container_id
    assert len(job.transport.paths) == fails_at_question
    assert job.published() == []


def test_another_account_cannot_answer_for_the_earlier_one_so_nothing_is_sent(
    job: InstagramJobHarness,
) -> None:
    job.end_a_try_unclearly("555")

    delivery = job.run(job.start(), account_id="another-account")

    assert delivery.failure_reason == EARLIER_TRY_ON_ANOTHER_ACCOUNT_REASON
    assert (delivery.instagram_container_id, delivery.instagram_container_account_id) == (
        "555",
        PRETEND_ACCOUNT_ID,
    )
    assert job.transport.paths == []


# --- clear failures ----------------------------------------------------------------------------


def how_many_requests(job: InstagramJobHarness, ending: str) -> int:
    return sum(path.endswith(ending) for path in job.transport.paths)


def test_a_big_video_is_posted_as_a_copy_with_the_same_width_and_height(
    job: InstagramJobHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(instagram_file, "MOST_BYTES_SENT_AS_IT_IS", 10)
    sizes: list[tuple[int | None, int | None]] = []

    @contextmanager
    def look_at_the_video(video_path: Path) -> Iterator[str | None]:
        assert video_path != job.video_path
        probed = probe_media(video_path)
        picture = None if probed is None else probed.first_stream("video")
        assert picture is not None
        sizes.append((picture.width, picture.height))
        with open_link_on_this_computer(video_path) as link:
            yield link

    job.open_video_link = look_at_the_video
    assert job.run(job.start()).status == "posted"
    assert sizes == [(90, 160)]  # the made-up video's own size


def test_a_download_that_fails_once_is_tried_again_with_a_new_link(
    job: InstagramJobHarness,
) -> None:
    job.pretend.post("/pretend/next-download-fails")
    assert job.run(job.start()).status == "posted"
    assert (how_many_requests(job, "/media"), len(job.published())) == (2, 1)


def test_when_full_hd_does_not_get_through_nothing_is_posted(job: InstagramJobHarness) -> None:
    job.pretend.post("/pretend/next-two-downloads-fail")

    delivery = job.run(job.start())

    assert (delivery.status, delivery.failure_reason) == ("failed", DOWNLOAD_FAILED_REASON)
    assert delivery.instagram_container_id is None
    assert how_many_requests(job, "/media") == MOST_DOWNLOAD_TRIES == 2
    assert how_many_requests(job, "/media_publish") == 0
    assert job.published() == []


def test_without_a_link_nothing_is_sent_and_the_reason_says_so(job: InstagramJobHarness) -> None:
    job.open_video_link = no_link
    delivery = job.run(job.start())
    assert (delivery.status, delivery.failure_reason) == ("failed", NO_LINK_REASON)
    assert job.transport.paths == []


def test_a_link_that_goes_wrong_unexpectedly_posts_nothing(job: InstagramJobHarness) -> None:
    def broken_link(video_path: Path) -> AbstractContextManager[str | None]:
        raise RuntimeError("odd")

    job.open_video_link = broken_link
    assert job.run(job.start()).failure_reason == WENT_WRONG_BEFORE_PUBLISHING
    assert job.published() == []


def test_a_lost_connection_is_not_tried_again_by_itself(job: InstagramJobHarness) -> None:
    def lose_the_connection(path: str) -> None:
        raise httpx2.ConnectError("no connection")

    job.transport.before_request = lose_the_connection
    delivery = job.run(job.start())
    assert (delivery.status, delivery.failure_reason) == ("failed", UNREACHABLE_REASON)
    assert how_many_requests(job, "/media") == 1


def test_a_copy_that_cannot_be_made_sends_nothing(job: InstagramJobHarness, tmp_path: Path) -> None:
    job.video_path = tmp_path / "gone.mp4"
    delivery = job.run(job.start())
    assert (delivery.status, delivery.failure_reason) == ("failed", COPY_FAILED_REASON)
    assert job.transport.paths == []


def test_after_a_real_refusal_to_publish_the_next_try_still_asks_about_that_container_first(
    job: InstagramJobHarness,
) -> None:
    job.pretend.post("/pretend/next-publish-hits-the-daily-limit")

    refused = job.run(job.start())

    assert (refused.status, refused.failure_reason) == ("failed", DAILY_LIMIT_REASON)
    assert refused.instagram_container_id is not None
    assert refused.instagram_container_account_id == PRETEND_ACCOUNT_ID
    assert job.published() == []
    job.transport.paths.clear()
    job.waits.clear()

    posted = job.run(job.start())

    assert job.transport.paths[:2] == [f"/v27.0/{refused.instagram_container_id}"] * 2
    assert job.waits[0] == SECONDS_BEFORE_ASKING_AGAIN
    assert posted.status == "posted"
    assert len(job.published()) == 1


# --- when Simone itself goes wrong -------------------------------------------------------------


def test_nothing_is_published_when_the_container_cannot_be_saved_first(
    job: InstagramJobHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    post = job.start()
    monkeypatch.setattr(
        post_to_instagram_job, "save_container_before_publishing", lambda *_, **__: False
    )
    delivery = job.run(post)
    assert delivery.failure_reason == WENT_WRONG_BEFORE_PUBLISHING

    def database_is_gone(*_: object, **__: object) -> bool:
        raise RuntimeError("no database")

    monkeypatch.setattr(post_to_instagram_job, "save_container_before_publishing", database_is_gone)
    assert job.run(job.start()).failure_reason == WENT_WRONG_BEFORE_PUBLISHING
    assert not any(path.endswith("/media_publish") for path in job.transport.paths)
    assert job.published() == []


def test_a_try_that_was_already_given_up_publishes_nothing(job: InstagramJobHarness) -> None:
    older = job.start()
    record_posting_failure(job.session, older.posting_try_on("instagram"), reason="Stopped")
    job.start()

    assert job.run(older).status == "posting"  # the newer try is left alone
    assert job.published() == []


def test_a_crash_while_publishing_keeps_the_container_so_the_next_try_asks_first(
    job: InstagramJobHarness, caplog: pytest.LogCaptureFixture
) -> None:
    def crash_at_publish(path: str) -> None:
        if path.endswith("/media_publish"):
            raise RuntimeError("secret-token")

    job.transport.before_request = crash_at_publish

    delivery = job.run(job.start())

    assert (delivery.status, delivery.failure_reason) == ("failed", WENT_WRONG_WHILE_PUBLISHING)
    assert delivery.instagram_container_id is not None
    assert "secret-token" not in caplog.text


def test_a_posted_reel_that_cannot_be_saved_is_logged_as_an_error_with_its_id(
    job: InstagramJobHarness, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def publish_while_the_try_is_given_up(*_: object, **__: object) -> PublishedReel:
        record_posting_failure(job.session, running.posting_try_on("instagram"), reason="Stopped")
        return PublishedReel("777", PROFILE)

    monkeypatch.setattr(post_to_instagram_job, "publish_reel", publish_while_the_try_is_given_up)
    running = job.start()

    delivery = job.run(running)

    assert delivery.instagram_container_id is not None  # the next try asks Instagram first
    errors = [record.getMessage() for record in caplog.records if record.levelno == logging.ERROR]
    assert any("instagram" in line and "777" in line for line in errors)
