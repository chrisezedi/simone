"""Tests for the posts repository (one post per finished video, with its written draft) against
the real test database."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from core.db.briefs_repo import get_brief, list_briefs
from core.db.post_deliveries_repo import PostPlatform, record_posted, record_posting_failure
from core.db.posts_repo import (
    DRAFT_INTERRUPTED_REASON,
    MakePostOutcome,
    PostRecord,
    edit_post,
    fail_draft,
    finish_draft,
    get_post_for_brief,
    interrupt_writing_draft_for_brief,
    interrupt_writing_drafts,
    make_post_for_finished_video,
    record_draft_prompt_and_model,
    start_another_draft,
    start_posting,
)
from tests.db.test_videos_repo import finish, queue_video, start_video


def make_finished_video(session: Session, topic: str = "why cats") -> str:
    brief_id = start_video(session, topic)
    assert finish(session, brief_id)
    return brief_id


def make_the_post(
    session: Session,
    brief_id: str,
    *,
    title: str = "why cats",
    credits_line: str | None = None,
    has_ai_content: bool = False,
) -> MakePostOutcome:
    return make_post_for_finished_video(
        session, brief_id, title=title, credits_line=credits_line, has_ai_content=has_ai_content
    )


def make_post(
    session: Session,
    topic: str = "why cats",
    *,
    credits_line: str | None = None,
    has_ai_content: bool = False,
) -> str:
    brief_id = make_finished_video(session, topic)
    assert (
        make_the_post(
            session, brief_id, title=topic, credits_line=credits_line, has_ai_content=has_ai_content
        )
        == "made"
    )
    return brief_id


def post_of(session: Session, brief_id: str) -> PostRecord:
    found = get_post_for_brief(session, brief_id)
    assert found is not None
    return found


def finish_first_draft(session: Session, brief_id: str, *, cost_usd: float = 0.01) -> None:
    assert finish_draft(
        session,
        brief_id,
        draft_started_at=post_of(session, brief_id).updated_at,
        title="Why cats purr",
        description="Cats purr for more than one reason.",
        numbers_to_check=["25"],
        cost_usd=cost_usd,
        langfuse_trace_id="trace-draft",
    )


def start_on(session: Session, brief_id: str, *platforms: PostPlatform) -> PostRecord:
    """Start posting to the platforms, as the Post button does."""
    started = start_posting(
        session, brief_id, platforms=platforms, title="T", description="D", privacy="public"
    )
    assert isinstance(started, PostRecord)
    return started


def put_on_platform(session: Session, post: PostRecord, platform: PostPlatform) -> None:
    """The platform has the video."""
    assert record_posted(
        session,
        post.posting_try_on(platform),
        platform_post_id="id-there",
        address=f"https://{platform}.example/id-there",
    )


class TestMakingThePost:
    def test_there_is_no_post_before_one_is_made(self, session: Session) -> None:
        brief_id = make_finished_video(session)
        assert get_post_for_brief(session, brief_id) is None

    def test_a_finished_video_gets_a_post_with_the_topic_as_title_and_a_draft_being_written(
        self, session: Session
    ) -> None:
        brief_id = make_finished_video(session, "why cats")

        assert make_the_post(session, brief_id) == "made"

        post = post_of(session, brief_id)
        assert post.brief_id == brief_id
        assert post.deliveries == ()
        assert post.draft_status == "writing"
        assert post.draft_failure_reason is None
        assert post.title == "why cats"
        assert post.description == ""
        assert post.credits_line is None
        assert post.edited_by_owner is False
        assert post.has_ai_content is False
        assert post.numbers_to_check == []
        assert post.privacy == "public"
        assert post.draft_cost_usd == Decimal(0)
        assert post.prompt_version is None
        assert post.model is None
        assert post.langfuse_trace_id is None

    def test_the_callers_title_credits_line_and_ai_flag_are_stored_at_once(
        self, session: Session
    ) -> None:
        brief_id = make_finished_video(session)

        assert (
            make_the_post(
                session,
                brief_id,
                title="Cats",
                credits_line="Photos edited, credited on screen.",
                has_ai_content=True,
            )
            == "made"
        )

        post = post_of(session, brief_id)
        assert post.title == "Cats"
        assert post.credits_line == "Photos edited, credited on screen."
        assert post.has_ai_content is True

    def test_the_credits_line_is_still_there_when_the_first_draft_fails(
        self, session: Session
    ) -> None:
        credits_line = "Photos edited, credited on screen. Licences: https://cc.test/by/4.0/"
        brief_id = make_post(session, credits_line=credits_line, has_ai_content=True)

        assert fail_draft(session, brief_id, reason="The model did not answer.", cost_usd=0.0)

        post = post_of(session, brief_id)
        assert post.draft_status == "failed"
        assert post.credits_line == credits_line
        assert post.has_ai_content is True

    def test_a_finished_draft_leaves_the_credits_line_and_ai_flag_alone(
        self, session: Session
    ) -> None:
        brief_id = make_post(session, credits_line="Photos edited.", has_ai_content=True)

        finish_first_draft(session, brief_id)

        post = post_of(session, brief_id)
        assert post.credits_line == "Photos edited."
        assert post.has_ai_content is True

    def test_asking_again_makes_nothing_new_and_says_so(self, session: Session) -> None:
        brief_id = make_post(session)

        assert make_the_post(session, brief_id) == "already_there"

        assert session.execute(sa.text("SELECT count(*) FROM posts")).scalar_one() == 1

    def test_a_brief_that_does_not_exist_gets_no_post(self, session: Session) -> None:
        assert make_the_post(session, "b_missing") == "no_finished_video"

    def test_a_video_still_waiting_gets_no_post(self, session: Session) -> None:
        brief_id = queue_video(session)
        assert make_the_post(session, brief_id) == "no_finished_video"
        assert get_post_for_brief(session, brief_id) is None

    def test_two_requests_at_once_make_one_post_and_one_hears_it_was_made(
        self, session: Session, migrated_engine: sa.Engine
    ) -> None:
        brief_id = make_finished_video(session)

        def ask() -> str:
            with Session(migrated_engine) as other_session:
                return make_the_post(other_session, brief_id)

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = sorted(pool.map(lambda _: ask(), range(2)))

        assert outcomes == ["already_there", "made"]
        assert session.execute(sa.text("SELECT count(*) FROM posts")).scalar_one() == 1

    def test_deleting_the_brief_deletes_its_post(self, session: Session) -> None:
        brief_id = make_post(session)
        session.execute(sa.text("DELETE FROM briefs WHERE id = :id"), {"id": brief_id})
        session.commit()
        assert session.execute(sa.text("SELECT count(*) FROM posts")).scalar_one() == 0


class TestTheTableRefusesBadRows:
    def insert_post(self, session: Session, brief_id: str, **changes: object) -> None:
        values: dict[str, object] = {
            "title": "t",
            "description": "",
            "draft_status": "writing",
            "draft_failure_reason": None,
            "draft_cost_usd": 0,
        }
        values.update(changes)
        session.execute(
            sa.text(
                "INSERT INTO posts (video_id, draft_status, "
                "draft_failure_reason, title, description, draft_cost_usd) "
                "SELECT id, CAST(:draft_status AS post_draft_status), "
                ":draft_failure_reason, :title, :description, :draft_cost_usd "
                "FROM videos WHERE brief_id = :brief_id"
            ),
            {**values, "brief_id": brief_id},
        )

    @pytest.mark.parametrize(
        "changes",
        [
            {"title": "x" * 101},
            {"description": "x" * 5001},
            {"draft_cost_usd": -1},
            {"draft_status": "ready", "draft_failure_reason": "no"},
            {"draft_status": "failed", "draft_failure_reason": None},
            {"draft_status": "writing", "draft_failure_reason": "no"},
        ],
    )
    def test_each_bad_row_is_refused(self, session: Session, changes: dict[str, object]) -> None:
        brief_id = make_finished_video(session)
        with pytest.raises(IntegrityError):
            self.insert_post(session, brief_id, **changes)
        session.rollback()

    def test_a_good_row_is_accepted(self, session: Session) -> None:
        brief_id = make_finished_video(session)
        self.insert_post(session, brief_id, title="x" * 100, description="y" * 5000)
        session.commit()
        assert post_of(session, brief_id).title == "x" * 100


class TestRecordingThePromptAndModel:
    def test_they_are_saved_while_a_draft_is_being_written(self, session: Session) -> None:
        brief_id = make_post(session)

        assert record_draft_prompt_and_model(
            session,
            brief_id,
            draft_started_at=post_of(session, brief_id).updated_at,
            prompt_version=3,
            model="anthropic/claude",
        )

        post = post_of(session, brief_id)
        assert (post.prompt_version, post.model) == (3, "anthropic/claude")

    def test_they_are_not_saved_when_no_draft_is_being_written(self, session: Session) -> None:
        brief_id = make_post(session)
        finish_first_draft(session, brief_id)

        assert not record_draft_prompt_and_model(
            session,
            brief_id,
            draft_started_at=post_of(session, brief_id).updated_at,
            prompt_version=4,
            model="m",
        )

        assert post_of(session, brief_id).prompt_version is None


class TestFinishingADraft:
    def test_it_saves_the_text_and_numbers_and_adds_the_cost(self, session: Session) -> None:
        brief_id = make_post(session)
        record_draft_prompt_and_model(
            session,
            brief_id,
            draft_started_at=post_of(session, brief_id).updated_at,
            prompt_version=3,
            model="m",
        )

        finish_first_draft(session, brief_id, cost_usd=0.012)

        post = post_of(session, brief_id)
        assert post.draft_status == "ready"
        assert post.title == "Why cats purr"
        assert post.description == "Cats purr for more than one reason."
        assert post.numbers_to_check == ["25"]
        assert post.draft_cost_usd == Decimal("0.012")
        assert post.langfuse_trace_id == "trace-draft"
        assert (post.prompt_version, post.model) == (3, "m")
        assert post.draft_failure_reason is None

    def test_it_clears_the_owners_edit_mark(self, session: Session) -> None:
        brief_id = make_post(session)
        finish_first_draft(session, brief_id)
        assert edit_post(session, brief_id, title="My title") == "saved"
        assert post_of(session, brief_id).edited_by_owner
        assert start_another_draft(session, brief_id, replace_owner_edits=True) == "started"

        finish_first_draft(session, brief_id)

        post = post_of(session, brief_id)
        assert not post.edited_by_owner
        assert post.title == "Why cats purr"

    def test_it_changes_nothing_when_no_draft_is_being_written(self, session: Session) -> None:
        brief_id = make_post(session)
        finish_first_draft(session, brief_id)

        late = finish_draft(
            session,
            brief_id,
            draft_started_at=post_of(session, brief_id).updated_at,
            title="Late",
            description="Late",
            numbers_to_check=[],
            cost_usd=0.5,
            langfuse_trace_id=None,
        )

        assert late is False
        post = post_of(session, brief_id)
        assert post.title == "Why cats purr"
        assert post.draft_cost_usd == Decimal("0.01")


class TestTellingDraftsApart:
    """A job's writes only ever change the draft it started with, never a newer one."""

    def start_second_draft_after_the_first_was_stopped(
        self, session: Session, brief_id: str
    ) -> None:
        assert interrupt_writing_draft_for_brief(session, brief_id)
        assert start_another_draft(session, brief_id, replace_owner_edits=True) == "started"

    def test_a_late_finish_by_an_older_draft_changes_nothing(self, session: Session) -> None:
        brief_id = make_post(session)
        first_draft_started_at = post_of(session, brief_id).updated_at
        self.start_second_draft_after_the_first_was_stopped(session, brief_id)

        late = finish_draft(
            session,
            brief_id,
            draft_started_at=first_draft_started_at,
            title="Late",
            description="Late",
            numbers_to_check=[],
            cost_usd=0.5,
            langfuse_trace_id="late-trace",
        )

        assert late is False
        post = post_of(session, brief_id)
        assert (post.draft_status, post.title) == ("writing", "why cats")
        assert post.draft_cost_usd == Decimal(0)

    def test_a_late_failure_or_prompt_record_by_an_older_draft_changes_nothing(
        self, session: Session
    ) -> None:
        brief_id = make_post(session)
        first_draft_started_at = post_of(session, brief_id).updated_at
        self.start_second_draft_after_the_first_was_stopped(session, brief_id)

        failed = fail_draft(
            session,
            brief_id,
            reason="late",
            cost_usd=0.5,
            draft_started_at=first_draft_started_at,
        )
        recorded = record_draft_prompt_and_model(
            session,
            brief_id,
            draft_started_at=first_draft_started_at,
            prompt_version=9,
            model="old",
        )

        assert (failed, recorded) == (False, False)
        post = post_of(session, brief_id)
        assert (post.draft_status, post.prompt_version, post.draft_cost_usd) == (
            "writing",
            None,
            Decimal(0),
        )

    def test_the_newer_draft_can_still_be_finished_by_its_own_job(self, session: Session) -> None:
        brief_id = make_post(session)
        self.start_second_draft_after_the_first_was_stopped(session, brief_id)
        second_draft_started_at = post_of(session, brief_id).updated_at

        assert record_draft_prompt_and_model(
            session,
            brief_id,
            draft_started_at=second_draft_started_at,
            prompt_version=2,
            model="new",
        )
        assert finish_draft(
            session,
            brief_id,
            draft_started_at=second_draft_started_at,
            title="Second",
            description="Second text.",
            numbers_to_check=[],
            cost_usd=0.01,
            langfuse_trace_id=None,
        )

        assert post_of(session, brief_id).title == "Second"

    def test_recording_the_prompt_keeps_the_moment_the_draft_started(
        self, session: Session
    ) -> None:
        brief_id = make_post(session)
        started_at = post_of(session, brief_id).updated_at

        assert record_draft_prompt_and_model(
            session, brief_id, draft_started_at=started_at, prompt_version=1, model="m"
        )

        assert post_of(session, brief_id).updated_at == started_at


class TestFailingADraft:
    def test_it_keeps_the_text_and_adds_the_cost(self, session: Session) -> None:
        brief_id = make_post(session)

        assert fail_draft(
            session,
            brief_id,
            reason="The model did not answer.",
            cost_usd=0.004,
            langfuse_trace_id="trace-failed",
        )

        post = post_of(session, brief_id)
        assert post.draft_status == "failed"
        assert post.draft_failure_reason == "The model did not answer."
        assert post.title == "why cats"
        assert post.description == ""
        assert post.draft_cost_usd == Decimal("0.004")
        assert post.langfuse_trace_id == "trace-failed"

    def test_it_changes_nothing_when_no_draft_is_being_written(self, session: Session) -> None:
        brief_id = make_post(session)
        finish_first_draft(session, brief_id)

        assert not fail_draft(session, brief_id, reason="late", cost_usd=0.5)

        assert post_of(session, brief_id).draft_status == "ready"
        assert post_of(session, brief_id).draft_cost_usd == Decimal("0.01")


class TestWritingAnotherDraft:
    def test_a_failed_draft_can_be_written_again_and_keeps_the_old_text(
        self, session: Session
    ) -> None:
        brief_id = make_post(session)
        fail_draft(session, brief_id, reason="no", cost_usd=0.0)

        assert start_another_draft(session, brief_id, replace_owner_edits=False) == "started"

        post = post_of(session, brief_id)
        assert post.draft_status == "writing"
        assert post.draft_failure_reason is None
        assert post.title == "why cats"
        assert post.prompt_version is None
        assert post.langfuse_trace_id is None

    def test_a_ready_draft_can_be_written_again_and_costs_add_up(self, session: Session) -> None:
        brief_id = make_post(session)
        finish_first_draft(session, brief_id, cost_usd=0.01)

        assert start_another_draft(session, brief_id, replace_owner_edits=False) == "started"
        finish_first_draft(session, brief_id, cost_usd=0.02)

        assert post_of(session, brief_id).draft_cost_usd == Decimal("0.03")

    def test_it_is_refused_while_a_draft_is_being_written(self, session: Session) -> None:
        brief_id = make_post(session)
        assert start_another_draft(session, brief_id, replace_owner_edits=True) == "already_writing"

    def test_it_is_refused_while_posting_and_once_a_platform_has_the_video(
        self, session: Session
    ) -> None:
        brief_id = make_post(session)
        finish_first_draft(session, brief_id)
        post = start_on(session, brief_id, "youtube")
        assert not post.can_write_again
        assert start_another_draft(session, brief_id, replace_owner_edits=True) == "being_posted"

        put_on_platform(session, post, "youtube")

        assert start_another_draft(session, brief_id, replace_owner_edits=True) == "already_posted"
        assert not post_of(session, brief_id).can_write_again

    def test_it_is_allowed_after_posting_failed(self, session: Session) -> None:
        brief_id = make_post(session)
        finish_first_draft(session, brief_id)
        post = start_on(session, brief_id, "youtube")
        record_posting_failure(session, post.posting_try_on("youtube"), reason="no")

        assert post_of(session, brief_id).can_write_again
        assert start_another_draft(session, brief_id, replace_owner_edits=True) == "started"

    def test_it_is_refused_after_the_owner_edited_unless_they_agree(self, session: Session) -> None:
        brief_id = make_post(session)
        finish_first_draft(session, brief_id)
        edit_post(session, brief_id, description="Mine")

        refused = start_another_draft(session, brief_id, replace_owner_edits=False)

        assert refused == "owner_edits_need_consent"
        assert post_of(session, brief_id).draft_status == "ready"
        assert post_of(session, brief_id).description == "Mine"

    def test_when_the_owner_agrees_the_old_text_stays_until_the_new_draft_arrives(
        self, session: Session
    ) -> None:
        brief_id = make_post(session)
        finish_first_draft(session, brief_id)
        edit_post(session, brief_id, description="Mine")

        assert start_another_draft(session, brief_id, replace_owner_edits=True) == "started"

        post = post_of(session, brief_id)
        assert post.description == "Mine"
        assert post.edited_by_owner

    def test_a_missing_post_is_named(self, session: Session) -> None:
        assert start_another_draft(session, "b_none", replace_owner_edits=True) == "no_such_post"


class TestTheOwnersEdit:
    def test_only_the_given_fields_change(self, session: Session) -> None:
        brief_id = make_post(session)
        finish_first_draft(session, brief_id)

        assert edit_post(session, brief_id, title="Mine") == "saved"

        post = post_of(session, brief_id)
        assert post.title == "Mine"
        assert post.description == "Cats purr for more than one reason."
        assert post.privacy == "public"

    def test_changing_the_title_or_description_marks_the_post_as_edited(
        self, session: Session
    ) -> None:
        brief_id = make_post(session)
        fail_draft(session, brief_id, reason="no", cost_usd=0.0)

        edit_post(session, brief_id, description="Mine")

        assert post_of(session, brief_id).edited_by_owner

    def test_privacy_alone_does_not_mark_the_post_as_edited(self, session: Session) -> None:
        brief_id = make_post(session)
        finish_first_draft(session, brief_id)

        assert edit_post(session, brief_id, privacy="unlisted") == "saved"

        post = post_of(session, brief_id)
        assert post.privacy == "unlisted"
        assert not post.edited_by_owner

    def test_saving_the_same_text_again_does_not_mark_the_post_as_edited(
        self, session: Session
    ) -> None:
        brief_id = make_post(session)
        finish_first_draft(session, brief_id)

        edit_post(
            session,
            brief_id,
            title="Why cats purr",
            description="Cats purr for more than one reason.",
        )

        assert not post_of(session, brief_id).edited_by_owner

    def test_the_mark_stays_once_set(self, session: Session) -> None:
        brief_id = make_post(session)
        finish_first_draft(session, brief_id)
        edit_post(session, brief_id, title="Mine")

        edit_post(session, brief_id, privacy="private")

        assert post_of(session, brief_id).edited_by_owner

    def test_it_is_refused_while_a_draft_is_being_written(self, session: Session) -> None:
        brief_id = make_post(session)
        assert edit_post(session, brief_id, title="Mine") == "draft_being_written"
        assert post_of(session, brief_id).title == "why cats"

    def test_it_is_refused_while_posting_and_allowed_until_every_platform_has_the_video(
        self, session: Session
    ) -> None:
        brief_id = make_post(session)
        finish_first_draft(session, brief_id)
        post = start_on(session, brief_id, "youtube")
        assert not post.can_edit
        assert edit_post(session, brief_id, title="Mine") == "being_posted"

        put_on_platform(session, post, "youtube")
        assert post_of(session, brief_id).can_edit
        assert edit_post(session, brief_id, title="Mine") == "saved"

        put_on_platform(session, start_on(session, brief_id, "instagram"), "instagram")
        assert not post_of(session, brief_id).can_edit
        assert edit_post(session, brief_id, title="Later") == "posted_everywhere"
        assert post_of(session, brief_id).title == "T"

    def test_a_missing_post_is_named(self, session: Session) -> None:
        assert edit_post(session, "b_none", title="Mine") == "no_such_post"

    def test_a_title_over_the_limit_is_refused_by_the_table(self, session: Session) -> None:
        brief_id = make_post(session)
        finish_first_draft(session, brief_id)
        with pytest.raises(IntegrityError):
            edit_post(session, brief_id, title="x" * 101)


class TestInterruptedDrafts:
    def test_startup_fails_every_draft_still_being_written(self, session: Session) -> None:
        first = make_post(session, "first")
        second = make_post(session, "second")
        third = make_post(session, "third")
        finish_first_draft(session, third)

        interrupted = interrupt_writing_drafts(session)

        assert sorted(interrupted) == sorted([first, second])
        for brief_id in (first, second):
            post = post_of(session, brief_id)
            assert post.draft_status == "failed"
            assert (
                post.draft_failure_reason
                == DRAFT_INTERRUPTED_REASON
                == "Simone was stopped while writing it"
            )
        assert post_of(session, third).draft_status == "ready"

    def test_shutdown_fails_one_briefs_draft_only(self, session: Session) -> None:
        first = make_post(session, "first")
        second = make_post(session, "second")

        assert interrupt_writing_draft_for_brief(session, first)
        assert not interrupt_writing_draft_for_brief(session, first)

        assert post_of(session, first).draft_status == "failed"
        assert post_of(session, second).draft_status == "writing"


class TestTheBriefsCardNumbers:
    def test_the_summary_carries_the_drafts_cost_and_whether_one_is_being_written(
        self, session: Session
    ) -> None:
        brief_id = make_post(session)
        summary = list_briefs(session).items[0]
        assert summary.is_writing_post is True
        assert summary.post_draft_cost_usd == Decimal(0)

        finish_first_draft(session, brief_id, cost_usd=0.012)

        summary = list_briefs(session).items[0]
        assert summary.is_writing_post is False
        assert summary.post_draft_cost_usd == Decimal("0.012")

    def test_the_single_brief_read_carries_them_too(self, session: Session) -> None:
        brief_id = make_post(session)
        record = get_brief(session, brief_id)
        assert record is not None
        assert record.is_writing_post is True
        assert record.post_draft_cost_usd == Decimal(0)

    def test_a_brief_without_a_post_has_no_cost_and_is_not_writing(self, session: Session) -> None:
        make_finished_video(session)
        summary = list_briefs(session).items[0]
        assert summary.is_writing_post is False
        assert summary.post_draft_cost_usd is None

    def test_the_active_list_includes_a_brief_whose_post_is_being_written(
        self, session: Session
    ) -> None:
        brief_id = make_post(session)
        assert [item.id for item in list_briefs(session, active=True).items] == [brief_id]

        finish_first_draft(session, brief_id)

        assert list_briefs(session, active=True).items == []
