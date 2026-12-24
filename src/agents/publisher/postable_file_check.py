"""Can this video file be posted as a YouTube Short? A plain sentence saying why not, or None.

It asks ffprobe (``agents/video/media_checks.probe_media``) for the picture's size and the
length. The board asks every 3 seconds while a draft is being written, and each time the panel
is opened or changed, so each answer is remembered per file path, size and modified time, and
ffprobe is only run again when the file changes.

Rules: a Short may be square or vertical (never wider than tall) and at most 3 minutes, exactly
3 minutes included. When ffprobe can't run, or can't say, the file is not called the wrong
shape: the answer is None, and it isn't remembered so the next ask tries again.
"""

import threading
from pathlib import Path

from agents.video.media_checks import ProbedMedia, probe_media
from core.api.show_in_folder import CANNOT_OPEN_VIDEO_FILE
from core.finished_video_store import video_file_state_on_this_computer

FILE_MOVED_SENTENCE = "The video file was moved or deleted"
WRONG_SHAPE_SENTENCE = "YouTube Shorts must be vertical or square"
TOO_LONG_SENTENCE = "YouTube Shorts can be at most 3 minutes"
CANNOT_OPEN_SENTENCE = CANNOT_OPEN_VIDEO_FILE
LONGEST_SHORT_SECONDS = 180.0
MOST_REMEMBERED_ANSWERS = 256

# What a file looked like when asked about: its path, size in bytes and modified time.
FileFingerprint = tuple[str, int, int]

_remembered_answers: dict[FileFingerprint, str | None] = {}
_remembered_answers_lock = threading.Lock()


def reason_video_file_cannot_be_posted(video_path: Path) -> str | None:
    """One of the sentences, or None when the file can be posted or can't be judged."""
    file_state = video_file_state_on_this_computer(str(video_path))
    if file_state == "cannot_open":
        return CANNOT_OPEN_SENTENCE
    fingerprint = _fingerprint_or_none(video_path)
    if fingerprint is None:
        return FILE_MOVED_SENTENCE
    with _remembered_answers_lock:
        if fingerprint in _remembered_answers:
            return _remembered_answers[fingerprint]
    probed = probe_media(video_path)
    if probed is None:
        return None
    reason = _reason_from_probe(probed)
    _remember(fingerprint, reason)
    return reason


def _fingerprint_or_none(video_path: Path) -> FileFingerprint | None:
    """The file's path, size and modified time, or None when it isn't a readable file."""
    try:
        status = video_path.stat()
    except OSError:
        return None
    if not video_path.is_file():
        return None
    return (str(video_path), status.st_size, status.st_mtime_ns)


def _remember(fingerprint: FileFingerprint, reason: str | None) -> None:
    with _remembered_answers_lock:
        if len(_remembered_answers) >= MOST_REMEMBERED_ANSWERS:
            _remembered_answers.clear()
        _remembered_answers[fingerprint] = reason


def _reason_from_probe(probed: ProbedMedia) -> str | None:
    picture = probed.first_stream("video")
    if picture is not None and picture.width and picture.height and picture.width > picture.height:
        return WRONG_SHAPE_SENTENCE
    if probed.duration_seconds is not None and probed.duration_seconds > LONGEST_SHORT_SECONDS:
        return TOO_LONG_SENTENCE
    return None
