"""The rulebook: version plus the criteria the code checks in feature 1."""

from simone.rulebook import CRITERIA, RULEBOOK_VERSION, criterion


def test_version_is_one() -> None:
    assert RULEBOOK_VERSION == 1


def test_defines_m1_and_m3_checked_by_code() -> None:
    assert [c.id for c in CRITERIA] == ["M1", "M3"]
    assert all(c.checked_by == "code" for c in CRITERIA)


def test_every_criterion_has_name_and_fails_when() -> None:
    for c in CRITERIA:
        assert c.name.strip()
        assert c.fails_when.strip()


def test_lookup_by_id() -> None:
    assert criterion("M1").name == "Format"
    assert criterion("M3").name == "Grounding"


def test_check_names_are_plain_words() -> None:
    from simone.rulebook import check_name

    assert check_name("M1", "code") == "Format check"
    assert check_name("M3", "code") == "Quote check"
