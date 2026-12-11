from pathlib import Path

from agents.video.resume_marks import fingerprint_of, has_mark, remove_mark, save_mark


def test_a_result_counts_as_saved_only_with_a_matching_mark(tmp_path: Path) -> None:
    plan = tmp_path / "shot-plan.json"
    made_from = fingerprint_of("the voiceovers", "the timings")
    assert not has_mark(plan, made_from)  # nothing saved yet
    plan.write_text("{}")
    assert not has_mark(plan, made_from)  # saved, but no mark: maybe half-made
    save_mark(plan, made_from)
    assert has_mark(plan, made_from)
    assert not has_mark(plan, fingerprint_of("new voiceovers", "the timings"))


def test_a_result_whose_file_is_gone_isnt_saved(tmp_path: Path) -> None:
    chapter = tmp_path / "chapter-01.js"
    chapter.write_text("code")
    save_mark(chapter, "abc")
    chapter.unlink()
    assert not has_mark(chapter, "abc")


def test_removing_a_mark_forgets_the_result(tmp_path: Path) -> None:
    chapter = tmp_path / "chapter-01.js"
    chapter.write_text("code")
    save_mark(chapter, "abc")
    remove_mark(chapter)
    assert not has_mark(chapter, "abc")
    remove_mark(chapter)  # removing twice is fine


def test_fingerprints_tell_parts_apart() -> None:
    assert fingerprint_of("ab", "c") != fingerprint_of("a", "bc")
    assert fingerprint_of("x") == fingerprint_of("x")
