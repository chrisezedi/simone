"""The music library, and the one track chosen to play quietly under each video.

**The library** lives outside the repo, at ``~/Library/Application Support/Simone/music/``:
calm, unobtrusive Kevin MacLeod tracks from incompetech.com (free under CC BY 4.0, with credit)
and a ``tracks.json`` listing each one's id, file, title, mood tags, credit line and licence
URL. It is optional: with no library, a video is made without music and a note says so.

**The choice** is a simple rule, not a model: the topic's words suggest moods (animals and
nature -> "nature"/"warm"; power, money, conflict and the like -> "serious"/"reflective";
anything else -> "curious"/"light"), and the track sharing the most mood tags wins. Ties are
broken by the topic itself, so the same topic always gets the same track. The choice is saved
in the working folder (``music-choice.json``), so a rerun keeps it.
"""

import logging
import zlib
from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel, ValidationError

from simone.video.video_working_folder import VideoWorkingFolder, save_text_in_one_piece
from simone.video.word_timing import normalised_word

logger = logging.getLogger(__name__)

TRACKS_FILE_NAME = "tracks.json"
CC_BY_4_URL = "http://creativecommons.org/licenses/by/4.0/"

NATURE_WORDS = frozenset(
    {"animal", "lion", "tiger", "elephant", "bird", "whale", "shark", "fish", "insect", "bee",
     "ant", "cat", "dog", "wolf", "bear", "monkey", "ape", "snake", "frog", "species", "wildlife",
     "nature", "forest", "jungle", "ocean", "sea", "river", "lake", "tree", "plant", "flower",
     "mane", "maneless", "savanna", "desert", "mountain", "coral", "reef", "evolution", "habitat"}
)  # fmt: skip
SERIOUS_WORDS = frozenset(
    {"power", "grid", "electricity", "energy", "blackout", "collapse", "collapsing", "economy",
     "economic", "inflation", "debt", "money", "price", "war", "conflict", "crisis", "election",
     "government", "law", "court", "disease", "pandemic", "climate", "poverty", "oil", "fuel",
     "infrastructure", "corruption", "tax", "bank", "market", "unemployment", "famine"}
)  # fmt: skip


class MusicTrack(BaseModel):
    """One entry of ``tracks.json``."""

    id: str
    file: str  # inside the music folder
    title: str
    moods: list[str]
    credit_line: str  # exactly as Incompetech asks for it
    licence_url: str
    source_page: str | None = None


class _TracksFile(BaseModel):
    tracks: list[MusicTrack]


def incompetech_credit_line(title: str) -> str:
    """The credit Incompetech asks for (its FAQ and each track page's attribution code)."""
    return (
        f'"{title}" Kevin MacLeod (incompetech.com) Licensed under Creative Commons: '
        f"By Attribution 4.0 License {CC_BY_4_URL}"
    )


def load_music_library(music_dir: Path) -> list[MusicTrack] | None:
    """The tracks whose files are there; ``None`` when there is no usable library."""
    try:
        listed = _TracksFile.model_validate_json((music_dir / TRACKS_FILE_NAME).read_bytes())
    except (OSError, ValidationError):
        return None
    playable = [track for track in listed.tracks if (music_dir / track.file).is_file()]
    return playable or None


def moods_for_topic(topic: str) -> set[str]:
    """The moods a topic suggests, from its words (see the module docstring)."""
    words = {normalised_word(word) for word in topic.split()}
    words |= {word.removesuffix("s") for word in words}
    moods = {"calm"}
    if words & NATURE_WORDS:
        moods |= {"nature", "warm"}
    if words & SERIOUS_WORDS:
        moods |= {"serious", "reflective"}
    if len(moods) == 1:
        moods |= {"curious", "light"}
    return moods


def choose_track(topic: str, tracks: Sequence[MusicTrack]) -> MusicTrack:
    """The track sharing the most mood tags with the topic; ties broken by the topic, so the
    same topic always gets the same track. ``tracks`` must not be empty."""
    wanted = moods_for_topic(topic)
    best_score = max(len(wanted & set(track.moods)) for track in tracks)
    best = [track for track in tracks if len(wanted & set(track.moods)) == best_score]
    return best[zlib.crc32(topic.encode("utf-8")) % len(best)]


def choose_and_save_music(
    topic: str, folder: VideoWorkingFolder, music_dir: Path
) -> MusicTrack | None:
    """The video's track: the saved choice when it is still in the library, else a new choice,
    saved. ``None`` when there is no usable library."""
    library = load_music_library(music_dir)
    if library is None:
        return None
    saved = _saved_choice(folder)
    if saved is not None and any(track.id == saved.id for track in library):
        return saved
    chosen = choose_track(topic, library)
    save_text_in_one_piece(folder.music_choice_path, chosen.model_dump_json(indent=2))
    return chosen


def _saved_choice(folder: VideoWorkingFolder) -> MusicTrack | None:
    try:
        return MusicTrack.model_validate_json(folder.music_choice_path.read_bytes())
    except (OSError, ValidationError):
        return None
