"""Where finished videos live: the one place that decides it.

Simone keeps its finished videos in a library it owns (``videos_dir``, by default
``~/Library/Application Support/Simone/videos``), never in a folder the owner's Mac guards:
macOS can refuse to let the server open a file in ``~/Downloads`` even though the file is there
(December 2026, the 18 December videos). The board plays from the library, and the owner takes
a copy with Download.

The database keeps each video's ``video_path`` as the store gave it. Saving and playing go
through ``FinishedVideoStore``; today it is a local folder. The board's cards, panels and the
posting check ask ``video_file_state_on_this_computer`` directly, since they run for every listed
video. A deployed Simone that keeps videos in cloud storage needs a second store and those
checks moved onto it (in the backlog).
"""

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal, Protocol

from agents.video.video_folder_naming import choose_video_folder, safe_topic
from agents.video.video_outcome import CREDITS_FILE_NAME
from agents.video.video_working_folder import copy_file_in_one_piece, save_text_in_one_piece

# "ready": it opens. "missing": no file there (moved or deleted). "cannot_open": the file is
# there but the server isn't allowed to read it.
VideoFileState = Literal["ready", "missing", "cannot_open"]


@dataclass(frozen=True)
class SavedVideo:
    video_path: Path
    credits_path: Path
    file_bytes: int


class VideoFileUnavailableError(Exception):
    """A saved video that can't be played, and why (``missing`` or ``cannot_open``)."""

    def __init__(self, state: VideoFileState, video_path: str) -> None:
        super().__init__(f"{video_path}: {state}")
        self.state = state
        self.video_path = video_path


def video_file_state_on_this_computer(video_path: str) -> VideoFileState:
    """Whether a video file on this computer can be played, found by opening it: a file macOS
    blocks still passes ``is_file()``. The board's cards and panels ask this for every listed
    video, so it stays a plain function; a cloud store would answer from its own records."""
    path = Path(video_path)
    try:
        if not path.is_file():
            return "missing"
        with path.open("rb"):
            return "ready"
    except FileNotFoundError:
        return "missing"
    except OSError:  # refused, even to look: a folder on the way that can't be searched
        return "cannot_open"


class FinishedVideoStore(Protocol):
    def save_video(
        self, *, topic: str, day: date, rendered_video: Path, credits_text: str
    ) -> SavedVideo: ...

    def video_file_state(self, video_path: str) -> VideoFileState: ...

    def readable_video_file(self, video_path: str) -> Path: ...


class LocalFolderVideoStore:
    """Finished videos in a folder on this computer: ``<root>/<YYYY-MM-DD> <topic>/``, holding
    ``<topic>.mp4`` and ``credits.txt``."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def save_video(
        self, *, topic: str, day: date, rendered_video: Path, credits_text: str
    ) -> SavedVideo:
        """Copy the rendered video and write its credits into a new folder. Raises ``OSError``
        when the library can't be written to."""
        folder = choose_video_folder(self.root, topic, day)
        folder.mkdir(parents=True, exist_ok=True)
        video_path = folder / f"{safe_topic(topic)}.mp4"
        copy_file_in_one_piece(rendered_video, video_path)
        credits_path = folder / CREDITS_FILE_NAME
        save_text_in_one_piece(credits_path, credits_text)
        return SavedVideo(video_path, credits_path, video_path.stat().st_size)

    def video_file_state(self, video_path: str) -> VideoFileState:
        return video_file_state_on_this_computer(video_path)

    def readable_video_file(self, video_path: str) -> Path:
        """The file to play or upload, or ``VideoFileUnavailableError`` saying why there is none."""
        state = self.video_file_state(video_path)
        if state != "ready":
            raise VideoFileUnavailableError(state, video_path)
        return Path(video_path)
