"""The working folder: where every step saves its output, each file saved in one piece."""

from pathlib import Path

import pytest

from simone.video.video_working_folder import (
    VideoJobRecord,
    VideoWorkingFolder,
    copy_file_in_one_piece,
    partial_path_for,
    save_bytes_in_one_piece,
)


def test_a_partial_file_is_hidden_and_keeps_its_extension(tmp_path: Path) -> None:
    assert partial_path_for(tmp_path / "video.mp4") == tmp_path / ".video.partial.mp4"


def test_saving_in_one_piece_leaves_only_the_finished_file(tmp_path: Path) -> None:
    target = tmp_path / "sub" / "voice.mp3"
    save_bytes_in_one_piece(target, b"abc")
    assert target.read_bytes() == b"abc"
    assert sorted(p.name for p in target.parent.iterdir()) == ["voice.mp3"]


def test_a_failed_write_leaves_no_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "voice.mp3"

    def broken_replace(source: Path, destination: Path) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("simone.video.video_working_folder.os.replace", broken_replace)
    with pytest.raises(OSError):
        save_bytes_in_one_piece(target, b"abc")
    assert list(tmp_path.iterdir()) == []


def test_copying_in_one_piece(tmp_path: Path) -> None:
    source = tmp_path / "a.mp4"
    source.write_bytes(b"video")
    destination = tmp_path / "out" / "b.mp4"
    copy_file_in_one_piece(source, destination)
    assert destination.read_bytes() == b"video"
    assert sorted(p.name for p in destination.parent.iterdir()) == ["b.mp4"]


def test_the_folder_lays_out_each_steps_files(tmp_path: Path) -> None:
    folder = VideoWorkingFolder(tmp_path / "b_1")
    assert folder.picture_choice_path(7) == tmp_path / "b_1" / "pictures" / "frame-07.json"
    assert folder.voice_path == tmp_path / "b_1" / "voice.mp3"
    assert folder.timing_path == tmp_path / "b_1" / "timing.json"
    assert folder.rendered_video_path == tmp_path / "b_1" / "render" / "video.mp4"


def test_the_job_record_adds_up_each_steps_spending(tmp_path: Path) -> None:
    folder = VideoWorkingFolder(tmp_path / "b_1")
    assert folder.read_job_record() == VideoJobRecord()

    folder.add_spending("finding_pictures", 0.10)
    folder.add_spending("finding_pictures", 0.05)  # a retry of the same step adds to it
    folder.add_spending("voicing", 0.03)
    folder.add_spending("timing", None)  # nothing paid
    folder.record_render_seconds(41.5)

    record = folder.read_job_record()
    assert record.cost_usd_by_step == pytest.approx({"finding_pictures": 0.15, "voicing": 0.03})
    assert record.total_cost_usd() == pytest.approx(0.18)
    assert record.render_seconds == 41.5


def test_emptying_and_deleting_the_folder(tmp_path: Path) -> None:
    folder = VideoWorkingFolder(tmp_path / "b_1")
    save_bytes_in_one_piece(folder.voice_path, b"x")
    folder.empty()
    assert folder.root.is_dir()
    assert list(folder.root.iterdir()) == []
    folder.delete()
    assert not folder.root.exists()
