"""Resume marks: what each saved result of a 3D video was made from, so a run after a failure
reuses only results that still fit.

Each saved result (the plan, the pictures, a chapter, the checked page, the render) has a mark
file beside it, ``<file name>.made-from``, holding a fingerprint of everything it was made
from. A result counts as saved only when its file exists and its mark matches. The mark is
written after the result, so a half-saved result is never reused.
"""

import hashlib
from pathlib import Path

from agents.video.video_working_folder import save_text_in_one_piece

__all__ = ["fingerprint_of", "has_mark", "remove_mark", "save_mark"]

MARK_SUFFIX = ".made-from"


def fingerprint_of(*parts: str) -> str:
    """A SHA-256 of the parts, each one's length first, so ("ab", "c") != ("a", "bc")."""
    digest = hashlib.sha256()
    for part in parts:
        data = part.encode("utf-8")
        digest.update(f"{len(data)}:".encode())
        digest.update(data)
    return digest.hexdigest()


def _mark_path(result_path: Path) -> Path:
    return result_path.with_name(result_path.name + MARK_SUFFIX)


def save_mark(result_path: Path, fingerprint: str) -> None:
    save_text_in_one_piece(_mark_path(result_path), fingerprint + "\n")


def has_mark(result_path: Path, fingerprint: str) -> bool:
    if not result_path.exists():
        return False
    try:
        return _mark_path(result_path).read_text(encoding="utf-8").strip() == fingerprint
    except OSError:
        return False


def remove_mark(result_path: Path) -> None:
    _mark_path(result_path).unlink(missing_ok=True)
