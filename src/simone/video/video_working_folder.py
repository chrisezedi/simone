"""A video's working folder: where each step saves its output before the next begins (ADR 0035).

Layout, one folder per brief under ``video_work_dir``:

    pictures/frame-01.jpg    the frame's picture (JPEG, PNG or WebP)
    pictures/frame-01.json   what was chosen for it, and its credit (``FramePicture``)
    voice.mp3                the whole script, voiced
    timing.json              each frame's start and length (``FrameTimings``)
    render/                  the HyperFrames page, its assets, and render/video.mp4
    job-record.json          money spent per step, and the render time (``VideoJobRecord``)

Every file is saved in one piece: written under a hidden ``.partial`` name, then renamed, so a
half-written file never looks saved. Retry trusts only files that are complete and checked.
"""

import os
import shutil
from pathlib import Path

from pydantic import BaseModel, ValidationError

from simone.video.video_steps import VideoStep


def partial_path_for(path: Path) -> Path:
    """Where a file is written before it is complete: hidden, keeping its extension (HyperFrames
    picks the output format from it)."""
    return path.with_name(f".{path.stem}.partial{path.suffix}")


def save_bytes_in_one_piece(path: Path, data: bytes) -> None:
    """Write ``data`` to ``path`` under a temporary name, then rename it into place."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = partial_path_for(path)
    try:
        partial.write_bytes(data)
        os.replace(partial, path)
    finally:
        partial.unlink(missing_ok=True)


def save_text_in_one_piece(path: Path, text: str) -> None:
    save_bytes_in_one_piece(path, text.encode("utf-8"))


def copy_file_in_one_piece(source: Path, destination: Path) -> None:
    """Copy ``source`` to ``destination`` under a temporary name, then rename it into place."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = partial_path_for(destination)
    try:
        shutil.copyfile(source, partial)
        os.replace(partial, destination)
    finally:
        partial.unlink(missing_ok=True)


def move_into_place(partial: Path, path: Path) -> None:
    """Rename a checked, complete file to its saved name."""
    os.replace(partial, path)


class VideoJobRecord(BaseModel):
    """What the video has cost so far, per step (every attempt counts), and how long the
    render took. Kept in the working folder so a resumed video reports its whole cost."""

    cost_usd_by_step: dict[str, float] = {}
    render_seconds: float | None = None

    def total_cost_usd(self) -> float | None:
        if not self.cost_usd_by_step:
            return None
        return sum(self.cost_usd_by_step.values())


class VideoWorkingFolder:
    """The paths of one video's working folder, and its job record."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.pictures_dir = root / "pictures"
        self.voice_path = root / "voice.mp3"
        self.timing_path = root / "timing.json"
        self.render_dir = root / "render"
        self.rendered_video_path = self.render_dir / "video.mp4"
        self.job_record_path = root / "job-record.json"

    def picture_choice_path(self, frame_number: int) -> Path:
        return self.pictures_dir / f"frame-{frame_number:02d}.json"

    def picture_path(self, frame_number: int, extension: str) -> Path:
        return self.pictures_dir / f"frame-{frame_number:02d}.{extension}"

    def read_job_record(self) -> VideoJobRecord:
        try:
            return VideoJobRecord.model_validate_json(self.job_record_path.read_bytes())
        except (OSError, ValidationError):
            return VideoJobRecord()

    def add_spending(self, step: VideoStep, cost_usd: float | None) -> None:
        """Add what a step spent to its total; ``None`` (nothing known to be paid) adds nothing."""
        if cost_usd is None:
            return
        record = self.read_job_record()
        costs = dict(record.cost_usd_by_step)
        costs[step] = costs.get(step, 0.0) + cost_usd
        self._save(record.model_copy(update={"cost_usd_by_step": costs}))

    def record_render_seconds(self, seconds: float) -> None:
        self._save(self.read_job_record().model_copy(update={"render_seconds": seconds}))

    def _save(self, record: VideoJobRecord) -> None:
        save_text_in_one_piece(self.job_record_path, record.model_dump_json(indent=2))

    def empty(self) -> None:
        """Start fresh ("Make video again"): remove everything, keep the folder."""
        self.delete()
        self.root.mkdir(parents=True, exist_ok=True)

    def delete(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)
