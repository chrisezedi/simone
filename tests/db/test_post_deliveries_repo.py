"""Tests for posting to several platforms, against the real test database: who may start, and that
every result changes only its own platform's delivery."""

from concurrent.futures import ThreadPoolExecutor

import pytest
import sqlalchemy as sa
from sqlmodel import Session

from core.db.briefs_repo import get_brief, list_briefs
from core.db.post_deliveries_repo import (
    DeliveryRecord,
    PostPlatform,
    forget_container,
    record_posted,
    record_posting_failure,
    record_stopped_postings,
    save_container_before_publishing,
)
from core.db.posts_repo import PlatformAlreadyTaken, PostRecord, start_posting
from tests.db.test_posts_repo import (
    finish_first_draft,
    make_finished_video,
    make_post,
    post_of,
    put_on_platform,
    start_on,
)


@pytest.fixture
def brief_id(session: Session) -> str:
    """A brief whose post has its text ready."""
    return ready_post(session)


def ready_post(session: Session, topic: str = "why cats") -> str:
    brief_id = make_post(session, topic)
    finish_first_draft(session, brief_id)
    return brief_id


def delivery_of(session: Session, brief_id: str, platform: PostPlatform) -> DeliveryRecord:
    session.rollback()
    delivery = post_of(session, brief_id).delivery_on(platform)
    assert delivery is not None
    return delivery


class TestStartingToPost:
    def test_every_platform_starts_at_once_with_the_approved_text(
        self, session: Session, brief_id: str
    ) -> None:
        started = start_posting(
            session,
            brief_id,
            platforms=("instagram", "youtube"),
            title="Approved",
            description="Approved text",
            privacy="unlisted",
        )

        assert isinstance(started, PostRecord)
        assert (started.title, started.description, started.privacy) == (
            "Approved",
            "Approved text",
            "unlisted",
        )
        assert [(found.platform, found.status) for found in started.deliveries] == [
            ("youtube", "posting"),
            ("instagram", "posting"),
        ]
        assert post_of(session, brief_id) == started

    @pytest.mark.parametrize("is_posted", [False, True])
    def test_one_taken_platform_stops_them_all_and_changes_nothing(
        self, session: Session, brief_id: str, is_posted: bool
    ) -> None:
        post = start_on(session, brief_id, "youtube")
        if is_posted:
            put_on_platform(session, post, "youtube")
        before = post_of(session, brief_id)

        refused = start_posting(
            session,
            brief_id,
            platforms=("instagram", "youtube"),
            title="Other",
            description="Other",
            privacy="private",
        )

        assert refused == PlatformAlreadyTaken("youtube")
        assert post_of(session, brief_id) == before

    def test_two_presses_at_once_start_one_try_on_each_platform(
        self, session: Session, brief_id: str, migrated_engine: sa.Engine
    ) -> None:
        def press() -> bool:
            with Session(migrated_engine) as other_session:
                outcome = start_posting(
                    other_session,
                    brief_id,
                    platforms=("youtube", "instagram"),
                    title="T",
                    description="D",
                    privacy="public",
                )
            return isinstance(outcome, PostRecord)

        with ThreadPoolExecutor(max_workers=4) as pool:
            started = list(pool.map(lambda _: press(), range(4)))

        assert sorted(started) == [False, False, False, True]
        assert session.execute(sa.text("SELECT count(*) FROM post_deliveries")).scalar_one() == 2

    def test_a_failed_platform_can_start_again_and_keeps_its_saved_container(
        self, session: Session, brief_id: str
    ) -> None:
        first_try = start_on(session, brief_id, "instagram").posting_try_on("instagram")
        assert save_container_before_publishing(
            session, first_try, instagram_container_id="555", instagram_container_account_id="178"
        )
        record_posting_failure(session, first_try, reason="Lost")

        again = start_on(session, brief_id, "instagram").delivery_on("instagram")

        assert again is not None
        assert (again.status, again.failure_reason) == ("posting", None)
        assert (again.instagram_container_id, again.instagram_container_account_id) == (
            "555",
            "178",
        )

    def test_it_is_refused_while_a_draft_is_being_written_or_without_a_post(
        self, session: Session
    ) -> None:
        writing = make_post(session)
        without_post = make_finished_video(session)
        for brief_id, refusal in ((writing, "draft_being_written"), (without_post, "no_such_post")):
            outcome = start_posting(
                session,
                brief_id,
                platforms=("youtube",),
                title="T",
                description="D",
                privacy="public",
            )
            assert outcome == refusal
        assert session.execute(sa.text("SELECT count(*) FROM post_deliveries")).scalar_one() == 0


class TestResults:
    def test_each_result_changes_only_its_own_platform(
        self, session: Session, brief_id: str
    ) -> None:
        post = start_on(session, brief_id, "youtube", "instagram")

        assert record_posting_failure(
            session, post.posting_try_on("youtube"), reason="Lost", may_already_be_posted=True
        )
        assert delivery_of(session, brief_id, "instagram").status == "posting"
        assert record_posted(
            session,
            post.posting_try_on("instagram"),
            platform_post_id=None,
            address="https://www.instagram.com/example_account/",
        )

        youtube = delivery_of(session, brief_id, "youtube")
        instagram = delivery_of(session, brief_id, "instagram")
        assert (youtube.status, youtube.failure_reason, youtube.may_already_be_posted) == (
            "failed",
            "Lost",
            True,
        )
        assert (instagram.status, instagram.address, instagram.platform_post_id) == (
            "posted",
            "https://www.instagram.com/example_account/",
            None,
        )
        assert instagram.posted_at is not None

    def test_a_late_result_of_an_older_try_changes_nothing(
        self, session: Session, brief_id: str
    ) -> None:
        older_try = start_on(session, brief_id, "instagram").posting_try_on("instagram")
        record_posting_failure(session, older_try, reason="Stopped")
        start_on(session, brief_id, "instagram")

        assert not record_posted(session, older_try, platform_post_id="1", address="a")
        assert not record_posting_failure(session, older_try, reason="late")
        assert not save_container_before_publishing(
            session, older_try, instagram_container_id="1", instagram_container_account_id="2"
        )

        newer = delivery_of(session, brief_id, "instagram")
        assert (newer.status, newer.instagram_container_id) == ("posting", None)

    def test_a_failure_keeps_the_saved_container_and_only_forgetting_it_takes_it_away(
        self, session: Session, brief_id: str
    ) -> None:
        running = start_on(session, brief_id, "instagram").posting_try_on("instagram")
        save_container_before_publishing(
            session, running, instagram_container_id="5", instagram_container_account_id="1"
        )
        record_posting_failure(session, running, reason="Refused")
        failed = delivery_of(session, brief_id, "instagram")
        assert (failed.instagram_container_id, failed.instagram_container_account_id) == ("5", "1")

        next_try = start_on(session, brief_id, "instagram").posting_try_on("instagram")
        assert forget_container(session, next_try)
        settled = delivery_of(session, brief_id, "instagram")
        assert (
            settled.status,
            settled.instagram_container_id,
            settled.instagram_container_account_id,
        ) == (
            "posting",
            None,
            None,
        )

    def test_the_video_may_already_be_there_until_a_try_ends_posted(
        self, session: Session, brief_id: str
    ) -> None:
        unsure = start_on(session, brief_id, "youtube").posting_try_on("youtube")
        record_posting_failure(session, unsure, reason="Lost", may_already_be_posted=True)

        clean = start_on(session, brief_id, "youtube").posting_try_on("youtube")
        assert delivery_of(session, brief_id, "youtube").may_already_be_posted is True
        record_posting_failure(session, clean, reason="No connection")
        after_failure = delivery_of(session, brief_id, "youtube")
        assert (after_failure.failure_reason, after_failure.may_already_be_posted) == (
            "No connection",
            True,
        )

        start_on(session, brief_id, "youtube")
        record_stopped_postings(session, "youtube", reason="Stopped")
        assert delivery_of(session, brief_id, "youtube").may_already_be_posted is True

        last = start_on(session, brief_id, "youtube").posting_try_on("youtube")
        assert record_posted(session, last, platform_post_id="1", address="a")
        posted = delivery_of(session, brief_id, "youtube")
        assert (posted.status, posted.may_already_be_posted) == ("posted", False)


class TestStoppedServer:
    def test_each_platform_is_cleaned_up_apart_and_a_saved_container_stays(
        self, session: Session, brief_id: str
    ) -> None:
        other_brief = ready_post(session, "why dogs")
        post = start_on(session, brief_id, "youtube", "instagram")
        start_on(session, other_brief, "instagram")
        save_container_before_publishing(
            session,
            post.posting_try_on("instagram"),
            instagram_container_id="5",
            instagram_container_account_id="1",
        )

        assert (
            record_stopped_postings(session, "youtube", reason="Check", may_already_be_posted=True)
            == 1
        )
        assert delivery_of(session, brief_id, "instagram").status == "posting"
        assert (
            record_stopped_postings(
                session, "instagram", reason="Asks first", with_saved_container=True
            )
            == 1
        )
        assert (
            record_stopped_postings(
                session, "instagram", reason="Nothing posted", with_saved_container=False
            )
            == 1
        )

        assert delivery_of(session, brief_id, "youtube").may_already_be_posted is True
        stopped = delivery_of(session, brief_id, "instagram")
        assert (stopped.failure_reason, stopped.instagram_container_id) == ("Asks first", "5")
        never_published = delivery_of(session, other_brief, "instagram")
        assert (never_published.failure_reason, never_published.may_already_be_posted) == (
            "Nothing posted",
            False,
        )


class TestTheBoardList:
    def test_a_video_on_two_platforms_is_one_card_and_paging_still_works(
        self, session: Session
    ) -> None:
        brief_ids = [ready_post(session, topic) for topic in ("one", "two", "three")]
        for brief_id in brief_ids:
            post = start_on(session, brief_id, "youtube", "instagram")
            put_on_platform(session, post, "youtube")

        first_page = list_briefs(session, limit=2)
        second_page = list_briefs(session, limit=2, cursor=first_page.next_cursor)

        listed = [*first_page.items, *second_page.items]
        assert [item.id for item in listed] == sorted(brief_ids, reverse=True)
        assert second_page.next_cursor is None
        for item in listed:
            assert [(found.platform, found.status) for found in item.post_deliveries] == [
                ("youtube", "posted"),
                ("instagram", "posting"),
            ]
        assert get_brief(session, brief_ids[0]) is not None

    def test_the_active_list_has_a_brief_once_while_any_platform_is_posting(
        self, session: Session, brief_id: str
    ) -> None:
        post = start_on(session, brief_id, "youtube", "instagram")
        assert [item.id for item in list_briefs(session, active=True).items] == [brief_id]

        put_on_platform(session, post, "youtube")
        assert [item.id for item in list_briefs(session, active=True).items] == [brief_id]

        put_on_platform(session, post, "instagram")
        assert list_briefs(session, active=True).items == []

    def test_the_single_brief_read_carries_the_deliveries(
        self, session: Session, brief_id: str
    ) -> None:
        start_on(session, brief_id, "instagram")
        record = get_brief(session, brief_id)
        assert record is not None
        assert [found.platform for found in record.post_deliveries] == ["instagram"]
