"""Where a finished video is saved: ``<videos_dir>/<YYYY-MM-DD> <safe topic>/`` (ADR 0038)."""

from datetime import date
from pathlib import Path

import pytest

from simone.video.video_folder_naming import choose_video_folder, safe_topic

DAY = date(2026, 12, 3)


@pytest.mark.parametrize(
    ("topic", "expected"),
    [
        ("Why cats knock glasses over", "Why cats knock glasses over"),
        ('AC/DC: "the" <best>?|*\\', "ACDC the best"),
        ("tabs\tand\nnew lines\x00here", "tabsandnew lineshere"),
        ("  lots    of   spaces  ", "lots of spaces"),
        ("...hidden", "hidden"),
        ("/:*?", "Untitled video"),
        ("", "Untitled video"),
    ],
)
def test_safe_topic_removes_what_file_names_cannot_hold(topic: str, expected: str) -> None:
    assert safe_topic(topic) == expected


def test_a_long_topic_is_cut_at_60_characters_on_a_word_boundary() -> None:
    topic = "The many tribes of Nigeria and the languages they speak across the whole country"
    cut = safe_topic(topic)
    assert cut == "The many tribes of Nigeria and the languages they speak"
    assert len(cut) <= 60


def test_a_long_word_with_no_space_is_cut_at_60_characters() -> None:
    assert safe_topic("x" * 80) == "x" * 60


def test_the_folder_is_named_by_the_day_and_the_topic(tmp_path: Path) -> None:
    folder = choose_video_folder(tmp_path, "Why cats?", DAY)
    assert folder == tmp_path / "2026-12-03 Why cats"


def test_a_second_video_the_same_day_gets_a_number(tmp_path: Path) -> None:
    (tmp_path / "2026-12-03 Why cats").mkdir()
    (tmp_path / "2026-12-03 Why cats (2)").mkdir()
    assert choose_video_folder(tmp_path, "Why cats", DAY) == tmp_path / "2026-12-03 Why cats (3)"


def test_choosing_a_folder_does_not_make_it(tmp_path: Path) -> None:
    folder = choose_video_folder(tmp_path, "Why cats", DAY)
    assert not folder.exists()
