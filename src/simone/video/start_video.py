"""Starting a video for a brief, or saying plainly why it can't start (ADRs 0034, 0035).

- **Refused** when the brief doesn't exist, has no ready script, another video is being made,
  or it already has a video whose file still exists.
- **Started** when the brief has no video yet: a new ``making`` row and an empty working folder
  at ``<video_work_dir>/<brief_id>``.
- **Resumed** (Retry) when its video failed: the working folder is kept, so the job skips the
  steps already done.
- **Remade** ("Make video again") when its video is ready but the file was moved or deleted:
  the working folder is emptied and it starts from the first step.

Only one video may be making at a time; a clash on the database's "one making" index, from any
path, is the same refusal as finding one making first.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from sqlmodel import Session

from simone.db.briefs_repo import get_brief
from simone.db.videos_repo import (
    AnotherVideoIsMakingError,
    VideoStep,
    find_making_video_brief_id,
    get_script_to_film,
    get_video_for_brief,
    remake_missing_video,
    resume_failed_video,
    start_new_video,
)
from simone.video.video_working_folder import VideoWorkingFolder

VideoStartOutcome = Literal[
    "started",
    "resumed",
    "remade",
    "no_such_brief",
    "no_ready_script",
    "another_video_making",
    "already_made",
]


@dataclass(frozen=True)
class VideoStart:
    outcome: VideoStartOutcome
    topic: str | None = None
    making_brief_id: str | None = None  # the brief whose video is being made, when refused
    existing_video_path: str | None = None  # when it already has a video
    failed_step: VideoStep | None = None  # when resumed: where it stopped
    failure_reason: str | None = None


def start_video(session: Session, brief_id: str, video_work_dir: Path) -> VideoStart:
    """Put the brief's video in ``making``, or say why not. The caller then runs the job."""
    script = get_script_to_film(session, brief_id)
    if script is None:
        if get_brief(session, brief_id) is None:
            return VideoStart("no_such_brief")
        return VideoStart("no_ready_script")
    existing = get_video_for_brief(session, brief_id)
    making_brief_id = find_making_video_brief_id(session)
    if making_brief_id is not None:
        return VideoStart("another_video_making", making_brief_id=making_brief_id)
    try:
        if existing is None:
            start_new_video(
                session,
                brief_id,
                script_id=script.script_id,
                working_dir=str(video_work_dir / brief_id),
            )
            return VideoStart("started", topic=script.topic)
        if existing.status == "failed":
            resume_failed_video(session, brief_id)
            return VideoStart(
                "resumed",
                topic=script.topic,
                failed_step=existing.failed_step,
                failure_reason=existing.failure_reason,
            )
        if existing.video_path is not None and Path(existing.video_path).is_file():
            return VideoStart("already_made", existing_video_path=existing.video_path)
        remake_missing_video(session, brief_id)
    except AnotherVideoIsMakingError:
        return VideoStart(
            "another_video_making", making_brief_id=find_making_video_brief_id(session)
        )
    VideoWorkingFolder(Path(existing.working_dir)).empty()
    return VideoStart("remade", topic=script.topic)
