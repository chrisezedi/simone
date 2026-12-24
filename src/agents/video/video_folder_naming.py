"""Names for the video library folder a finished video is saved in (ADR 0038).

``<videos_dir>/<YYYY-MM-DD> <safe topic>/``, holding ``<safe topic>.mp4`` and ``credits.txt``.
A second video of the same topic on the same day gets " (2)", then " (3)", and so on.
"""

import re
from datetime import date
from pathlib import Path

# Characters macOS, Windows or a shell would trip on in a file name.
_NOT_ALLOWED_IN_FILE_NAMES = re.compile(r'[/\\:*?"<>|]')
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")
_RUNS_OF_SPACES = re.compile(r" {2,}")
SAFE_TOPIC_MAX_CHARACTERS = 60
TOPIC_WHEN_NOTHING_IS_LEFT = "Untitled video"


def safe_topic(topic: str) -> str:
    """The topic as a file name: characters not allowed in file names and control characters
    removed, spaces collapsed, leading dots dropped (they hide a file), and cut at 60
    characters on a word boundary."""
    cleaned = _NOT_ALLOWED_IN_FILE_NAMES.sub("", topic)
    cleaned = _CONTROL_CHARACTERS.sub("", cleaned)
    cleaned = _RUNS_OF_SPACES.sub(" ", cleaned).strip().lstrip(".").strip()
    if len(cleaned) > SAFE_TOPIC_MAX_CHARACTERS:
        cut = cleaned[: SAFE_TOPIC_MAX_CHARACTERS + 1]
        last_space = cut.rfind(" ")
        cleaned = cut[:last_space] if last_space > 0 else cut[:SAFE_TOPIC_MAX_CHARACTERS]
        cleaned = cleaned.rstrip()
    return cleaned or TOPIC_WHEN_NOTHING_IS_LEFT


def choose_video_folder(videos_dir: Path, topic: str, day: date) -> Path:
    """The first free folder name for this topic on this day; the folder isn't made here."""
    base_name = f"{day.isoformat()} {safe_topic(topic)}"
    candidate = videos_dir / base_name
    number = 2
    while candidate.exists():
        candidate = videos_dir / f"{base_name} ({number})"
        number += 1
    return candidate
