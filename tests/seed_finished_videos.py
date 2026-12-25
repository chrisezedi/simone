"""Put four board topics with finished videos in the test database, for trying the Publish panel.

Run it with ``uv run python -m tests.seed_finished_videos``. Each topic gets a fact-checked brief,
a ready script and a finished video with a real short mp4 (made with ffmpeg in a new temporary
folder) and the credits that video would show:

1. CC BY photos and an AI picture;
2. CC BY photos and videos, of two licence versions (4.0 and 3.0), already on YouTube only, as a
   video posted before Simone could post to Instagram;
3. no CC BY picture at all;
4. a landscape video, which YouTube Shorts refuses.

It only ever writes to the ``simone_test`` database, checked from the address itself, and it
needs the schema to be there (``DATABASE_URL=$TEST uv run alembic upgrade head``). Running it
again replaces the four topics, so it never fails on its own earlier run.
"""

import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import sqlalchemy as sa
from sqlmodel import Session

from agents.publisher.credits_line import summarise_credits
from agents.publisher.youtube_upload import youtube_address_of
from core.config import read_env_value
from core.db.briefs_repo import Judged, Pins, VerdictRow, complete_brief, create_running_brief
from core.db.connection import make_engine, session_factory
from core.db.post_deliveries_repo import record_posted
from core.db.posts_repo import (
    PostRecord,
    finish_draft,
    get_post_for_brief,
    make_post_for_finished_video,
    start_posting,
)
from core.db.scripts_repo import finish_script, record_script_prompt_and_model
from core.db.videos_repo import (
    claim_waiting_video,
    finish_video,
    get_script_to_film,
    queue_new_video,
)
from tests.finished_video_seed_data import SEED_TOPICS, SeedTopic

TEST_DATABASE_NAME = "simone_test"
VERTICAL_SIZE = "360x640"
LANDSCAPE_SIZE = "640x360"
VIDEO_SECONDS = 3
RULEBOOK_VERSION = 1
SEEDED_YOUTUBE_VIDEO_ID = "seededVid01"


class NotTheTestDatabaseError(Exception):
    """The address does not point at ``simone_test``; nothing was written."""


@dataclass(frozen=True)
class SeededVideo:
    """One topic put on the board, with where its video file is."""

    topic: str
    brief_id: str
    video_path: Path


def refuse_unless_test_database(database_url: str) -> None:
    """Raise ``NotTheTestDatabaseError`` unless the address names the ``simone_test`` database.
    The name is read from the address itself; an address that also names a database in its query
    (libpq lets that override the path) is refused."""
    parts = urlsplit(database_url)
    database_name = parts.path.lstrip("/")
    names_a_database_in_query = "dbname" in parse_qs(parts.query)
    if database_name != TEST_DATABASE_NAME or names_a_database_in_query:
        raise NotTheTestDatabaseError(
            f"Refusing to seed: the database is '{database_name or '(none)'}', not "
            f"'{TEST_DATABASE_NAME}'."
        )


def make_short_mp4(path: Path, size: str) -> None:
    """A real mp4 of a plain dark picture and silent sound, made with ffmpeg."""
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", f"color=c=0x1d2433:s={size}:d={VIDEO_SECONDS}:r=24",
            "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
            "-t", str(VIDEO_SECONDS), "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", str(path),
        ],
        check=True,
    )  # fmt: skip


def _forget_earlier_seed(session: Session) -> None:
    """Delete the briefs an earlier run put on the board (their scripts, videos and posts go
    with them), so running twice leaves four topics, not eight."""
    session.execute(
        sa.text("DELETE FROM briefs WHERE origin = 'api' AND topic = ANY(:topics)"),
        {"topics": [seed.topic for seed in SEED_TOPICS]},
    )
    session.commit()


def _verdict_rows(seed: SeedTopic) -> tuple[list[VerdictRow], Judged]:
    """The format check passing, and a passing accuracy and quote judge for every fact."""
    format_check = VerdictRow(
        criterion="M1", source="code", claim_id=None, verdict="pass",
        reason=None, rulebook_version=RULEBOOK_VERSION,
    )  # fmt: skip
    judge_rows = [
        VerdictRow(
            criterion=criterion, source="judge", claim_id=f"C{number}", verdict="pass",
            reason="The quote supports the fact.", rulebook_version=RULEBOOK_VERSION,
            judge_model="anthropic/claude-sonnet-5.5", judge_provider="anthropic",
            prompt_version="simone/judge-true@1", outcome="kept",
            fact={"text": fact.text, "quotes": [], "source_ids": ["S1"]},
        )
        for number, fact in enumerate(seed.facts, start=1)
        for criterion in ("M2", "M3")
    ]  # fmt: skip
    judged = Judged(
        verdicts=judge_rows,
        event={"judged": len(seed.facts), "removed": [], "unsure": [], "deleted_elements": []},
        judged_with={"M2": {"model": "typesafe/jev-1.14"}, "M3": {"model": "anthropic/seed"}},
    )
    return [format_check], judged


def _seed_brief_and_script(session: Session, seed: SeedTopic) -> str:
    """A passed, fact-checked board brief with a ready script. Returns its id."""
    brief_id = create_running_brief(session, topic=seed.topic, origin="api", forced=False)
    format_rows, judged = _verdict_rows(seed)
    completed = complete_brief(
        session,
        brief_id,
        brief=seed.to_gated_brief(),
        passed=True,
        verdicts=format_rows,
        rulebook_version=RULEBOOK_VERSION,
        pins=Pins(steps={}, embedding_model=None),
        judged=judged,
    )
    assert completed, "the seeded brief was not running"
    record_script_prompt_and_model(
        session, brief_id, prompt_name="scriptwriter/why_story", prompt_version=1, model="seeded"
    )
    finished = finish_script(
        session,
        brief_id,
        script=seed.to_script().model_dump(mode="json"),
        storyboard_markdown=f"# {seed.topic}\n",
        cost_usd=0.03,
        duration_seconds=20.0,
        langfuse_trace_id=None,
    )
    assert finished, "the seeded script was not writing"
    return brief_id


def _seed_finished_video(
    session: Session, brief_id: str, seed: SeedTopic, work_folder: Path
) -> Path:
    """Queue, claim and finish the brief's video, with a real mp4. Returns the file's path."""
    video_folder = work_folder / brief_id
    video_folder.mkdir(parents=True)
    video_path = video_folder / "video.mp4"
    make_short_mp4(video_path, LANDSCAPE_SIZE if seed.video_shape == "landscape" else VERTICAL_SIZE)
    script = get_script_to_film(session, brief_id)
    assert script is not None, "the seeded script is not ready"
    queue_new_video(
        session,
        brief_id,
        script_id=script.script_id,
        working_dir=str(video_folder / "work"),
        cost_limit_usd=3.0,
    )
    assert claim_waiting_video(session, brief_id)
    credits: list[object] = [dict(entry) for entry in seed.credits]
    finished = finish_video(
        session,
        brief_id,
        folder_path=str(video_folder),
        video_path=str(video_path),
        credits=credits,
        notes=[],
        part_names=[],
        anthropic_usd=0.9,
        openrouter_usd=0.25,
        render_seconds=12.0,
        file_bytes=video_path.stat().st_size,
        langfuse_trace_id=None,
    )
    assert finished, "the seeded video was not being made"
    return video_path


def _seed_post_on_youtube(session: Session, brief_id: str, seed: SeedTopic) -> None:
    """The video's post with its text written, posted to YouTube and to nowhere else."""
    credits = summarise_credits(seed.credits)
    make_post_for_finished_video(
        session,
        brief_id,
        title=seed.topic,
        credits_line=credits.credits_line,
        has_ai_content=credits.has_ai_content,
    )
    draft = get_post_for_brief(session, brief_id)
    assert draft is not None, "the seeded post was not made"
    finish_draft(
        session,
        brief_id,
        draft_started_at=draft.updated_at,
        title=seed.topic,
        description=seed.answer,
        numbers_to_check=[],
        cost_usd=0.01,
        langfuse_trace_id=None,
    )
    started = start_posting(
        session,
        brief_id,
        platforms=("youtube",),
        title=seed.topic,
        description=seed.answer,
        privacy="public",
    )
    assert isinstance(started, PostRecord), "the seeded post could not start"
    was_posted = record_posted(
        session,
        started.posting_try_on("youtube"),
        platform_post_id=SEEDED_YOUTUBE_VIDEO_ID,
        address=youtube_address_of(SEEDED_YOUTUBE_VIDEO_ID),
    )
    assert was_posted, "the seeded post was not being posted"


def seed_finished_videos(database_url: str, work_folder: Path) -> list[SeededVideo]:
    """Put the four topics on the board of the test database, with their video files made in
    ``work_folder``. Raises ``NotTheTestDatabaseError`` for any other database."""
    refuse_unless_test_database(database_url)
    engine = make_engine(database_url)
    seeded: list[SeededVideo] = []
    try:
        with session_factory(engine)() as session:
            _forget_earlier_seed(session)
            for seed in SEED_TOPICS:
                brief_id = _seed_brief_and_script(session, seed)
                video_path = _seed_finished_video(session, brief_id, seed, work_folder)
                if seed.is_already_on_youtube:
                    _seed_post_on_youtube(session, brief_id, seed)
                seeded.append(SeededVideo(seed.topic, brief_id, video_path))
    finally:
        engine.dispose()
    return seeded


def main() -> None:
    database_url = read_env_value("TEST_DATABASE_URL")
    if not database_url:
        raise SystemExit("TEST_DATABASE_URL is not set (put it in .env).")
    work_folder = Path(tempfile.mkdtemp(prefix="simone-seed-"))
    try:
        seeded = seed_finished_videos(database_url, work_folder)
    except NotTheTestDatabaseError as refusal:
        raise SystemExit(str(refusal)) from None
    print(f"Video files are in {work_folder}")
    for video in seeded:
        print(f"{video.topic}\n    {video.video_path}")


if __name__ == "__main__":
    main()
