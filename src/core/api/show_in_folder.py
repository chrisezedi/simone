"""Show in folder: open Finder with a made video selected (3D videos spec, "API and board").

Finder's reveal is macOS's ``open -R <path>``. The path is always the one recorded on the
video's row, passed as its own argument (never through a shell).
"""

import subprocess
import sys
from pathlib import Path

__all__ = [
    "FINDER_FAILED",
    "MOVED_OR_DELETED",
    "NOT_ON_A_MAC",
    "RevealFailedError",
    "can_reveal_in_finder",
    "reveal_in_finder",
]

MOVED_OR_DELETED = "The video file was moved or deleted"
# The file is there, but this computer won't let the server read it (macOS can do this to files
# in Downloads; December 2026).
CANNOT_OPEN_VIDEO_FILE = "Simone isn't allowed to open the video file"
NOT_ON_A_MAC = "Show in folder only works when Simone runs on a Mac"
FINDER_FAILED = "Finder couldn't show the video"
_REVEAL_TIMEOUT_SECONDS = 10.0


class RevealFailedError(Exception):
    """Finder's reveal exited with an error or took too long."""


def can_reveal_in_finder() -> bool:
    """The server is on a Mac, where ``open -R`` exists."""
    return sys.platform == "darwin"


def reveal_in_finder(path: Path) -> None:
    """Open Finder with ``path`` selected. Raises ``RevealFailedError`` if that fails."""
    try:
        result = subprocess.run(
            ["open", "-R", str(path)],
            capture_output=True,
            text=True,
            timeout=_REVEAL_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RevealFailedError(str(error)) from error
    if result.returncode != 0:
        raise RevealFailedError(f"open exited with {result.returncode}: {result.stderr.strip()}")
