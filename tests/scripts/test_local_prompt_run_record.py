"""What a run on local prompt files writes down, so two runs can be told apart."""

from scripts.local_prompt_run_record import build_local_prompt_run_metadata


def test_the_record_names_local_files_the_commit_and_a_fingerprint() -> None:
    record = build_local_prompt_run_metadata({"simone/reflect": "Review."}, "abc1234")
    assert record["prompt_source"] == "local files"
    assert record["git_commit"] == "abc1234"
    assert len(record["prompt_fingerprint"]) == 12


def test_the_fingerprint_changes_with_the_text_and_not_with_the_order() -> None:
    first = build_local_prompt_run_metadata({"a": "one", "b": "two"}, "abc1234")
    same = build_local_prompt_run_metadata({"b": "two", "a": "one"}, "abc1234")
    edited = build_local_prompt_run_metadata({"a": "one", "b": "two!"}, "abc1234")
    assert first == same
    assert first["prompt_fingerprint"] != edited["prompt_fingerprint"]
