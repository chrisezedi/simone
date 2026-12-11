"""The rulebook: version plus the criteria the code checks in feature 1."""

from agents.research.rulebook import CRITERIA, RULEBOOK_VERSION, criterion, reviewer_criteria


def test_version_is_three() -> None:
    assert RULEBOOK_VERSION == 3


def test_defines_m1_and_m3_checked_by_code() -> None:
    assert [c.id for c in CRITERIA] == ["M1", "M2"]
    assert all(c.checked_by == "code" for c in CRITERIA)


def test_every_criterion_has_name_and_fails_when() -> None:
    for c in CRITERIA:
        assert c.name.strip()
        assert c.fails_when.strip()


def test_lookup_by_id() -> None:
    assert criterion("M1").name == "Format"
    assert criterion("M2").name == "Grounding"


def test_check_names_are_plain_words() -> None:
    from agents.research.rulebook import check_name

    assert check_name("M1", "code") == "Format check"
    assert check_name("M2", "code") == "Quote check"


def test_code_criteria_unchanged_in_v2() -> None:
    assert [(c.id, c.checked_by) for c in CRITERIA] == [("M1", "code"), ("M2", "code")]


def test_reviewer_criteria_are_m3_m4_m5_m7_judged() -> None:
    items = reviewer_criteria()
    assert [c.id for c in items] == ["M2", "M3", "M4", "M5"]
    assert all(c.checked_by == "judge" for c in items)
    assert all(c.name.strip() and c.fails_when.strip() for c in items)


def test_reviewer_criteria_text() -> None:
    by_id = {c.id: c.fails_when for c in reviewer_criteria()}
    assert "same strength" in by_id["M2"]
    assert "myth" in by_id["M3"]
    assert "overstates" in by_id["M4"]
    assert "the answer" in by_id["M4"]
    assert "studies show" in by_id["M5"]


def test_judge_check_names() -> None:
    from agents.research.rulebook import check_name

    assert check_name("M2", "judge") == "Quote supports fact"
    assert check_name("M3", "judge") == "Accuracy check"
    assert check_name("M4", "judge") == "Overstatement check"
    assert check_name("M5", "judge") == "Attribution check"
