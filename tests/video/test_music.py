"""The music library and the one track chosen for each video (Incompetech, CC BY 4.0)."""

import json
from pathlib import Path

from simone.video.music import (
    MusicTrack,
    choose_and_save_music,
    choose_track,
    incompetech_credit_line,
    load_music_library,
    moods_for_topic,
)
from simone.video.video_working_folder import VideoWorkingFolder


def track(track_id: str, *moods: str) -> MusicTrack:
    title = track_id.replace("-", " ").title()
    return MusicTrack(
        id=track_id,
        file=f"{track_id}.mp3",
        title=title,
        moods=list(moods),
        credit_line=incompetech_credit_line(title),
        licence_url="http://creativecommons.org/licenses/by/4.0/",
    )


LIBRARY = [
    track("easy-lemon", "calm", "light", "curious"),
    track("calmant", "calm", "serious", "reflective"),
    track("windswept", "calm", "nature", "warm"),
]


def write_library(music_dir: Path, tracks: list[MusicTrack], *, files: bool = True) -> None:
    music_dir.mkdir(parents=True, exist_ok=True)
    (music_dir / "tracks.json").write_text(json.dumps({"tracks": [t.model_dump() for t in tracks]}))
    if files:
        for each in tracks:
            (music_dir / each.file).write_bytes(b"mp3")


def test_the_credit_line_is_the_one_incompetech_asks_for() -> None:
    assert incompetech_credit_line("Easy Lemon") == (
        '"Easy Lemon" Kevin MacLeod (incompetech.com) Licensed under Creative Commons: '
        "By Attribution 4.0 License http://creativecommons.org/licenses/by/4.0/"
    )


class TestTheChoice:
    def test_an_animal_topic_gets_a_nature_track(self) -> None:
        assert "nature" in moods_for_topic("Why are some lions maneless?")
        assert choose_track("Why are some lions maneless?", LIBRARY).id == "windswept"

    def test_a_news_or_infrastructure_topic_gets_a_serious_track(self) -> None:
        topic = "Why does Nigeria's power grid keep collapsing?"
        assert choose_track(topic, LIBRARY).id == "calmant"

    def test_any_other_topic_gets_a_light_curious_track(self) -> None:
        assert choose_track("What does airplane mode really do?", LIBRARY).id == "easy-lemon"

    def test_the_same_topic_always_gets_the_same_track(self) -> None:
        many = [track(f"t{i}", "calm", "curious") for i in range(5)]
        picks = {choose_track("How do magnets work?", many).id for _ in range(5)}
        assert len(picks) == 1


class TestTheLibrary:
    def test_tracks_whose_file_is_missing_are_left_out(self, tmp_path: Path) -> None:
        write_library(tmp_path, LIBRARY)
        (tmp_path / "calmant.mp3").unlink()
        library = load_music_library(tmp_path)
        assert library is not None
        assert [t.id for t in library] == ["easy-lemon", "windswept"]

    def test_a_missing_or_unreadable_library_is_none(self, tmp_path: Path) -> None:
        assert load_music_library(tmp_path / "nowhere") is None
        tmp_path.joinpath("tracks.json").write_text("not json")
        assert load_music_library(tmp_path) is None
        write_library(tmp_path, LIBRARY, files=False)
        assert load_music_library(tmp_path) is None  # no track can be played


class TestSavedChoice:
    def test_the_choice_is_saved_so_a_rerun_keeps_the_same_track(self, tmp_path: Path) -> None:
        music_dir = tmp_path / "music"
        write_library(music_dir, LIBRARY)
        folder = VideoWorkingFolder(tmp_path / "work")
        first = choose_and_save_music("Why are some lions maneless?", folder, music_dir)
        assert first is not None and first.id == "windswept"
        write_library(music_dir, [*LIBRARY, track("savanna", "nature", "warm", "calm")])
        again = choose_and_save_music("Why are some lions maneless?", folder, music_dir)
        assert again == first

    def test_no_library_means_no_music(self, tmp_path: Path) -> None:
        folder = VideoWorkingFolder(tmp_path / "work")
        assert choose_and_save_music("Lions", folder, tmp_path / "nowhere") is None
