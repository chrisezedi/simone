"""Move finished videos saved before the video library existed into it (December 2026).

    uv run python -m scripts.move_videos_to_library            # dry run: says what it would do
    uv run python -m scripts.move_videos_to_library --apply    # copies, then updates the database

Videos used to be saved in ``~/Downloads/Simone Videos``, where macOS can stop the server from
reading them. For each finished video outside the library, it copies a copy the server can read
(the working folder's render when it is the same size as the saved video, else the saved video
itself) into the library with its credits, checks the copy's size, and only then points the
database at it. Nothing is deleted: the Downloads copies and the renders stay where they are.
Running it again moves nothing more.
"""

import argparse
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal

from sqlmodel import Session

from agents.video.video_outcome import CREDITS_FILE_NAME
from core.api.video_credits import credit_lines
from core.config import ConfigError, load_settings_from_env
from core.db.connection import make_engine, session_factory
from core.db.videos_repo import ReadyVideoFile, list_ready_video_files, record_moved_video_file
from core.finished_video_store import LocalFolderVideoStore, video_file_state_on_this_computer

MoveOutcome = Literal[
    "would move", "moved", "already in the library", "no readable copy found", "copy failed"
]
RENDERED_VIDEO_IN_WORKING_FOLDER = Path("render") / "video.mp4"


@dataclass(frozen=True)
class MoveReportLine:
    brief_id: str
    topic: str
    outcome: MoveOutcome
    copied_from: Path | None = None
    library_path: Path | None = None
    problem: str | None = None


def move_videos_to_library(
    session: Session, library: LocalFolderVideoStore, *, apply: bool
) -> list[MoveReportLine]:
    """Move every finished video outside ``library`` into it (``apply``), or say what would be
    moved. One line per finished video."""
    return [
        _move_one_video(session, library, video, apply=apply)
        for video in list_ready_video_files(session)
    ]


def _move_one_video(
    session: Session, library: LocalFolderVideoStore, video: ReadyVideoFile, *, apply: bool
) -> MoveReportLine:
    if Path(video.video_path).is_relative_to(library.root):
        return MoveReportLine(video.brief_id, video.topic, "already in the library")
    source = _readable_copy(video)
    if source is None:
        return MoveReportLine(video.brief_id, video.topic, "no readable copy found")
    if not apply:
        return MoveReportLine(video.brief_id, video.topic, "would move", copied_from=source)
    try:
        saved = library.save_video(
            topic=video.topic,
            day=video.finished_at.date() if video.finished_at is not None else date.today(),
            rendered_video=source,
            credits_text=_credits_text(video),
        )
        if saved.file_bytes != source.stat().st_size:
            raise OSError(f"the copy of {source} in the library is the wrong size")
    except OSError as error:
        # The database still points at the old file; the next videos are still tried.
        return MoveReportLine(
            video.brief_id, video.topic, "copy failed", copied_from=source, problem=str(error)
        )
    record_moved_video_file(
        session,
        video.brief_id,
        folder_path=str(saved.video_path.parent),
        video_path=str(saved.video_path),
    )
    return MoveReportLine(
        video.brief_id, video.topic, "moved", copied_from=source, library_path=saved.video_path
    )


def _readable_copy(video: ReadyVideoFile) -> Path | None:
    """The working folder's render when it opens and matches the saved video's size (a later
    re-make may have replaced it), else the saved video when it opens, else None."""
    render = Path(video.working_dir) / RENDERED_VIDEO_IN_WORKING_FOLDER
    if _opens(render) and render.stat().st_size == video.file_bytes:
        return render
    saved = Path(video.video_path)
    return saved if _opens(saved) else None


def _opens(path: Path) -> bool:
    return video_file_state_on_this_computer(str(path)) == "ready"


def _credits_text(video: ReadyVideoFile) -> str:
    """The saved credits file when it can be read, else the credits written out from the
    database (the same lines the board shows)."""
    saved_credits = Path(video.video_path).parent / CREDITS_FILE_NAME
    try:
        return saved_credits.read_text(encoding="utf-8")
    except OSError:
        pass
    lines = []
    for line in credit_lines(video.style, video.credits):
        links = " ".join(link for link in (line.source_url, line.licence_url) if link is not None)
        lines.append(f"{line.text} {links}".strip())
    return f"Credits for {video.topic}\n\n" + "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="copy and update the database")
    arguments = parser.parse_args()
    try:
        settings = load_settings_from_env()
    except ConfigError as error:
        print(f"Setup problem: {error}")
        return 2
    library = LocalFolderVideoStore(settings.videos_dir)
    factory = session_factory(make_engine(settings.database_url))
    with factory() as session:
        report = move_videos_to_library(session, library, apply=arguments.apply)
    for line in report:
        where = f" from {line.copied_from}" if line.copied_from is not None else ""
        problem = f" ({line.problem})" if line.problem is not None else ""
        print(f"{line.outcome}: {line.topic}{where}{problem}")
    if not arguments.apply:
        print("Dry run: nothing was copied. Run again with --apply to move them.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
