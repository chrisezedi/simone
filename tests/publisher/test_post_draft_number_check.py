"""The check that every number in a draft comes from the material."""

import pytest

from agents.publisher.post_draft_number_check import (
    find_numbers_missing_from_material,
    keep_numbers_still_in_text,
)


def missing(draft: str, *material: str) -> list[str]:
    return find_numbers_missing_from_material(draft, material)


def test_a_draft_without_numbers_misses_none() -> None:
    assert missing("Lions sleep a lot.", "Lions sleep.") == []


def test_a_number_in_the_material_passes() -> None:
    assert missing("Lions sleep 20 hours.", "They sleep for 20 hours a day.") == []


def test_a_number_not_in_the_material_is_listed() -> None:
    assert missing("Lions sleep 20 hours.", "They sleep for 16 hours a day.") == ["20"]


def test_thousands_commas_are_ignored_either_way() -> None:
    assert missing("About 1,000 lions.", "There are 1000 lions.") == []
    assert missing("About 1000 lions.", "There are 1,000 lions.") == []


def test_trailing_decimal_zeros_are_ignored_either_way() -> None:
    assert missing("It costs 2.50 dollars.", "It costs 2.5 dollars.") == []
    assert missing("It costs 2.5 dollars.", "It costs 2.50 dollars.") == []
    assert missing("It weighs 3.0 kilos.", "It weighs 3 kilos.") == []


def test_a_different_decimal_is_not_the_same_number() -> None:
    assert missing("It costs 2.55 dollars.", "It costs 2.5 dollars.") == ["2.55"]


def test_a_number_glued_to_a_unit_percent_or_dollar_sign_is_found() -> None:
    assert missing("It is 50% wet, 10km long and $5 each.", "50 percent, 10 km, 5 dollars") == []
    assert missing("It is 51% wet.", "50 percent") == ["51"]
    assert missing("It is 11km long.", "10 km") == ["11"]
    assert missing("It costs $6 each.", "5 dollars") == ["6"]


def test_a_year_is_checked_like_any_number() -> None:
    assert missing("Built in 1887.", "It was built in 1887.") == []
    assert missing("Built in 1888.", "It was built in 1887.") == ["1888"]


def test_a_decade_such_as_1960s_is_checked_as_its_year() -> None:
    assert missing("Popular in the 1960s.", "It began in the 1960s.") == []
    assert missing("Popular in the 1960s.", "It began in 1960.") == []
    assert missing("Popular in the 1970s.", "It began in the 1960s.") == ["1970"]


def test_a_number_only_in_a_quote_counts_as_found() -> None:
    quote_text = 'The keeper said "we lit 300 lamps".'
    assert missing("They lit 300 lamps.", "A fact with no digits.", quote_text) == []


def test_a_number_is_not_found_inside_a_longer_number() -> None:
    assert missing("It is 50 metres.", "It is 150 metres.") == ["50"]


def test_a_year_after_a_comma_is_not_read_as_thousands() -> None:
    assert missing("In 1999, 2000 people came.", "1999 and 2000") == []


def test_each_missing_number_is_listed_once_in_the_order_it_first_appears() -> None:
    assert missing("7 and 8 and 7 and 1,000 and 1000.", "nothing") == ["7", "8", "1,000"]


@pytest.mark.parametrize("sentence_end", [".", "!", "?"])
def test_a_number_before_sentence_punctuation_is_read_whole(sentence_end: str) -> None:
    assert missing(f"They were 40{sentence_end}", "There were 40 of them") == []


# --- which listed numbers are still there -----------------------------------------------------


def test_a_listed_number_that_is_still_in_the_text_is_kept() -> None:
    assert keep_numbers_still_in_text(["25", "1,000"], "Over 25 lions and 1000 cubs") == [
        "25",
        "1,000",
    ]


def test_a_listed_number_that_was_edited_out_is_dropped() -> None:
    assert keep_numbers_still_in_text(["25", "40"], "Over 40 lions") == ["40"]


def test_a_number_inside_a_longer_number_does_not_keep_a_listed_one() -> None:
    assert keep_numbers_still_in_text(["25"], "Born in 1250") == []


def test_nothing_listed_keeps_nothing() -> None:
    assert keep_numbers_still_in_text([], "Over 25 lions") == []
