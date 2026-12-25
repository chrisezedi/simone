"""The seed command: four finished board videos in the test database, and no other database."""

from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlmodel import Session

from agents.publisher.credits_line import summarise_credits
from agents.publisher.postable_file_check import (
    WRONG_SHAPE_SENTENCE,
    reason_video_cannot_be_a_short,
)
from core.db.briefs_repo import get_brief, list_briefs
from core.db.connection import session_factory
from core.db.posts_repo import get_post_for_brief
from core.db.videos_repo import get_video_for_brief
from tests.finished_video_seed_data import SEED_TOPICS
from tests.seed_finished_videos import (
    NotTheTestDatabaseError,
    SeededVideo,
    refuse_unless_test_database,
    seed_finished_videos,
)

CC_BY_4 = "https://creativecommons.org/licenses/by/4.0/"
CC_BY_3 = "https://creativecommons.org/licenses/by/3.0/"


@pytest.mark.parametrize(
    "database_url",
    [
        "postgresql://simone:pw@127.0.0.1:5433/simone",
        "postgresql://simone:pw@127.0.0.1:5433/simone_test_backup",
        "postgresql://simone:pw@127.0.0.1:5433/",
        "postgresql://simone:pw@127.0.0.1:5433/simone_test?dbname=simone",
        "postgresql://simone_test:pw@127.0.0.1:5433/simone",
    ],
)
def test_any_database_but_the_test_one_is_refused(database_url: str) -> None:
    with pytest.raises(NotTheTestDatabaseError):
        refuse_unless_test_database(database_url)


def test_the_test_database_address_is_accepted() -> None:
    refuse_unless_test_database("postgresql://simone:pw@127.0.0.1:5433/simone_test")


def test_a_refused_database_is_never_touched(tmp_path: Path) -> None:
    with pytest.raises(NotTheTestDatabaseError):
        seed_finished_videos("postgresql://simone:pw@127.0.0.1:1/simone", tmp_path)
    assert list(tmp_path.iterdir()) == []


@pytest.fixture
def seeded(session: Session, test_database_url: str, tmp_path: Path) -> list[SeededVideo]:
    return seed_finished_videos(test_database_url, tmp_path)


def credits_of(session: Session, video: SeededVideo) -> list[dict[str, object]]:
    record = get_video_for_brief(session, video.brief_id)
    assert record is not None and record.credits is not None
    return [entry for entry in record.credits if isinstance(entry, dict)]


def test_four_topics_are_on_the_board_with_finished_videos_and_real_files(
    session: Session, migrated_engine: sa.Engine, seeded: list[SeededVideo]
) -> None:
    assert [video.topic for video in seeded] == [seed.topic for seed in SEED_TOPICS]
    for video in seeded:
        assert video.video_path.is_file() and video.video_path.stat().st_size > 0
        brief = get_brief(session, video.brief_id)
        assert brief is not None
        assert (brief.status, brief.passed, brief.script_status, brief.video_status) == (
            "complete",
            True,
            "ready",
            "ready",
        )
    with session_factory(migrated_engine)() as other:
        titles = [item.topic for item in list_briefs(other, origin="api").items]
    assert sorted(titles) == sorted(seed.topic for seed in SEED_TOPICS)


def test_each_brief_is_fact_checked_and_the_script_is_readable(
    session: Session, seeded: list[SeededVideo]
) -> None:
    for video in seeded:
        brief = get_brief(session, video.brief_id)
        assert brief is not None and brief.brief is not None
        assert len(brief.brief.claims) >= 8
        judge_rows = [verdict for verdict in brief.verdicts if verdict.source == "judge"]
        assert judge_rows and all(row.verdict == "pass" for row in judge_rows)


def test_the_credits_cover_the_cases_the_panel_must_handle(
    session: Session, seeded: list[SeededVideo]
) -> None:
    ai_and_photos, two_versions, no_cc_by, landscape = (
        summarise_credits(credits_of(session, video)) for video in seeded
    )
    assert ai_and_photos.has_ai_content is True
    assert ai_and_photos.credits_line == (f"Photos edited, credited on screen. Licences: {CC_BY_4}")
    assert two_versions.has_ai_content is False
    assert two_versions.credits_line == (
        f"Photos and videos edited, credited on screen. Licences: {CC_BY_4}, {CC_BY_3}"
    )
    assert no_cc_by.credits_line is None
    assert landscape.credits_line is not None


def test_only_the_landscape_file_cannot_be_posted_as_a_short(seeded: list[SeededVideo]) -> None:
    reasons = [reason_video_cannot_be_a_short(video.video_path) for video in seeded]
    assert reasons == [None, None, None, WRONG_SHAPE_SENTENCE]


def test_running_it_twice_does_not_fail_and_still_leaves_four_topics(
    session: Session, test_database_url: str, tmp_path: Path
) -> None:
    first = seed_finished_videos(test_database_url, tmp_path / "first")
    second = seed_finished_videos(test_database_url, tmp_path / "second")

    assert [video.topic for video in second] == [video.topic for video in first]
    session.rollback()
    count = session.execute(sa.text("SELECT count(*) FROM briefs")).scalar_one()
    assert count == 4


def test_only_the_second_video_is_already_posted_and_only_to_youtube(
    session: Session, seeded: list[SeededVideo]
) -> None:
    posts = [get_post_for_brief(session, video.brief_id) for video in seeded]
    assert [post is not None for post in posts] == [False, True, False, False]
    posted = posts[1]
    assert posted is not None
    assert [(found.platform, found.status) for found in posted.deliveries] == [
        ("youtube", "posted")
    ]
    assert (posted.can_edit, posted.credits_line is not None) == (True, True)
