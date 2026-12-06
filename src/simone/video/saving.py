"""Step 5, saving (ADR 0038): the video and its credits copied to Downloads.

``<videos_dir>/<YYYY-MM-DD> <safe topic>/`` gets ``<safe topic>.mp4`` and ``credits.txt`` (with
the music's credit when it has music), each
copied under a temporary name and then renamed, so a half-copied file never appears. The folder
is recorded before anything is copied into it, so retrying Saving reuses it and never makes a
" (2)" folder.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from simone.video.credits_text import write_credits_text
from simone.video.frame_pictures import FramePicture
from simone.video.video_folder_naming import choose_video_folder, safe_topic
from simone.video.video_steps import VideoStepError
from simone.video.video_working_folder import (
    VideoWorkingFolder,
    copy_file_in_one_piece,
    save_text_in_one_piece,
)

CREDITS_FILE_NAME = "credits.txt"


@dataclass(frozen=True)
class SavedVideo:
    folder: Path
    video_path: Path
    credits_path: Path
    file_bytes: int


def save_the_video(
    *,
    topic: str,
    pictures: Sequence[FramePicture],
    folder: VideoWorkingFolder,
    videos_dir: Path,
    folder_from_an_earlier_try: Path | None,
    remember_folder: Callable[[Path], None],
    voice_name: str,
    today: date,
    music_credit: str | None = None,
) -> SavedVideo:
    """Copy the rendered video and write its credits into the video's Downloads folder."""
    video_folder = folder_from_an_earlier_try or choose_video_folder(videos_dir, topic, today)
    if folder_from_an_earlier_try is None:
        remember_folder(video_folder)
    try:
        video_folder.mkdir(parents=True, exist_ok=True)
        video_path = video_folder / f"{safe_topic(topic)}.mp4"
        copy_file_in_one_piece(folder.rendered_video_path, video_path)
        credits_path = video_folder / CREDITS_FILE_NAME
        save_text_in_one_piece(
            credits_path,
            write_credits_text(topic, pictures, voice_name=voice_name, music_credit=music_credit),
        )
    except OSError as error:
        raise VideoStepError(
            "saving",
            f"Couldn't save the video: {video_folder} couldn't be written to "
            f"({error.strerror or type(error).__name__})",
            video_folder,
        ) from None
    return SavedVideo(
        folder=video_folder,
        video_path=video_path,
        credits_path=credits_path,
        file_bytes=video_path.stat().st_size,
    )
