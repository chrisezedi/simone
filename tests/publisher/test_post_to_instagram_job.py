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

from agents.publisher import post_to_instagram_job
from agents.publisher.instagram_account import InstagramAccount
from agents.publisher.instagram_addresses import REAL_INSTAGRAM_ADDRESSES
from agents.publisher.instagram_file import (
    COPY_SIZES_IN_SENDING_ORDER,
    CopySize,
    make_instagram_copy,
)
from agents.publisher.instagram_upload import (
    DAILY_LIMIT_REASON,
    PROCESSING_FAILED_REASON,
    PUBLISH_ANSWER_LOST_REASON,
    UNREACHABLE_REASON,
    PublishedReel,
)
from agents.publisher.post_to_instagram_job import (
    COPY_FAILED_REASON,
    EARLIER_TRY_ON_ANOTHER_ACCOUNT_REASON,
    EARLIER_TRY_UNKNOWN_REASON,
    SECONDS_BEFORE_ASKING_AGAIN,
    WENT_WRONG_BEFORE_PUBLISHING,
    WENT_WRONG_WHILE_PUBLISHING,
    InstagramPostingOrder,
    post_to_instagram,
)
from agents.publisher.temporary_video_link import OpenVideoLink, open_link_on_this_computer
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
        self.open_video_link: OpenVideoLink = no_link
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
        created = self.pretend.post(
            f"/v27.0/{PRETEND_ACCOUNT_ID}/media",
            data={"media_type": "REELS", "upload_type": "resumable", "caption": "earlier"},
            headers=GRAPH,
        ).json()
        self.pretend.post(
            f"/ig-api-upload/v27.0/{created['id']}",
            content=b"x",
            headers={"Authorization": "OAuth t", "offset": "0", "file_size": "1"},
        )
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


def test_instagram_downloads_the_full_hd_video_and_no_smaller_copy_is_sent(
    job: InstagramJobHarness,
) -> None:
    job.open_video_link = open_link_on_this_computer

    delivery = job.run(job.start())

    (reel,) = job.published()
    assert (reel["came_by_link"], reel["received_bytes"]) == (True, job.video_path.stat().st_size)
    assert (reel["caption"], reel["is_ai_generated"]) == ("D\n\nPhotos credited.", True)
    assert (delivery.status, delivery.address) == ("posted", reel["address"])
    assert not any(path.startswith("/ig-api-upload/") for path in job.transport.paths)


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


def test_when_instagram_cannot_use_the_link_a_smaller_copy_is_posted_once(
    job: InstagramJobHarness,
) -> None:
    job.open_video_link = open_link_on_this_computer
    job.pretend.post("/pretend/next-link-fails")

    assert job.run(job.start()).status == "posted"

    (reel,) = job.published()
    assert reel["came_by_link"] is False


def test_a_link_that_goes_wrong_unexpectedly_still_leaves_the_smaller_copy(
    job: InstagramJobHarness,
) -> None:
    def broken_link(video_path: Path) -> AbstractContextManager[str | None]:
        raise RuntimeError("odd")

    job.open_video_link = broken_link
    assert job.run(job.start()).status == "posted"
    assert len(job.published()) == 1


def test_a_reel_sent_by_link_is_found_after_a_lost_publish_answer(
    job: InstagramJobHarness,
) -> None:
    job.open_video_link = open_link_on_this_computer
    job.pretend.post("/pretend/next-publish-answer-is-lost")
    assert job.run(job.start()).status == "failed"

    assert job.run(job.start()).status == "posted"
    assert len(job.published()) == 1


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


def lose_the_file(
    job: InstagramJobHarness, times: int, ending: str = "failed-and-never-finishes"
) -> None:
    """Instagram loses the next ``times`` files: it answers "processing failed"."""
    uploads_seen: list[str] = []

    def lose_it(path: str) -> None:
        if path.startswith("/ig-api-upload/"):
            uploads_seen.append(path)
            if len(uploads_seen) <= times:
                job.pretend.post(f"/pretend/next-upload-answers-{ending}")

    job.transport.before_request = lose_it


def how_many_requests(job: InstagramJobHarness, ending: str) -> int:
    return sum(path.endswith(ending) for path in job.transport.paths)


def test_a_file_lost_three_times_is_one_failure_that_names_the_known_problem(
    job: InstagramJobHarness,
) -> None:
    lose_the_file(job, times=3)

    delivery = job.run(job.start())

    assert (delivery.status, delivery.failure_reason) == ("failed", PROCESSING_FAILED_REASON)
    assert delivery.instagram_container_id is None
    assert how_many_requests(job, "/media") == len(COPY_SIZES_IN_SENDING_ORDER) == 3
    assert job.published() == []


def test_a_lost_file_that_instagram_calls_finished_is_never_published(
    job: InstagramJobHarness,
) -> None:
    lose_the_file(job, times=3, ending="failed-but-finishes")

    delivery = job.run(job.start())

    assert (delivery.status, delivery.failure_reason) == ("failed", PROCESSING_FAILED_REASON)
    assert how_many_requests(job, "/media_publish") == 0


@pytest.mark.parametrize("times", [1, 2])
def test_after_a_lost_file_a_lighter_copy_is_sent_and_published_exactly_once(
    job: InstagramJobHarness, monkeypatch: pytest.MonkeyPatch, times: int
) -> None:
    sizes_made: list[CopySize] = []

    def make_and_remember(video_path: Path, folder: Path, size: CopySize) -> Path | None:
        sizes_made.append(size)
        return make_instagram_copy(video_path, folder, size)

    monkeypatch.setattr(
        "agents.publisher.post_to_instagram_job.make_instagram_copy", make_and_remember
    )
    lose_the_file(job, times)

    delivery = job.run(job.start())

    assert delivery.status == "posted"
    assert how_many_requests(job, "/media") == times + 1
    assert how_many_requests(job, "/media_publish") == 1
    assert sizes_made == list(COPY_SIZES_IN_SENDING_ORDER[: times + 1])
    assert len(job.published()) == 1


def test_any_other_failure_to_get_ready_is_not_tried_again_by_itself(
    job: InstagramJobHarness,
) -> None:
    def lose_the_connection(path: str) -> None:
        if path.startswith("/ig-api-upload/"):
            raise httpx2.ConnectError("no connection")

    job.transport.before_request = lose_the_connection
    delivery = job.run(job.start())
    assert (delivery.status, delivery.failure_reason) == ("failed", UNREACHABLE_REASON)
    assert how_many_requests(job, "/media") == 1


def test_a_file_whose_processing_ends_in_an_error_is_sent_again_too(
    job: InstagramJobHarness,
) -> None:
    job.pretend.post("/pretend/next-upload-fails")
    assert job.run(job.start()).status == "posted"
    assert (how_many_requests(job, "/media"), len(job.published())) == (2, 1)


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
