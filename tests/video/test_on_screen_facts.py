"""The on-screen fact check: each piece of text shown on screen must be said, word for word and
in order, in the script or the brief. The word matching (number words, one in ten, plurals,
decimals) is shared with the 3D look's fact check."""

from agents.video.on_screen_facts import (
    OnScreenText,
    find_on_screen_fact_problems,
    says,
    source_words_of,
    words_of,
)

SCRIPT_TEXT = (
    "A piston moves in four strokes. The fuel is squeezed to 1/10 of the space. "
    "About 1.5% of the heat is lost. One in ten engines uses 2 valves. "
    "Hoover Dam makes about 4 billion kilowatt hours a year."
)
BRIEF_TEXT = "Nikolaus Otto built the first four-stroke engine in 1876."


def problems(*texts: str) -> list[str]:
    shown = [
        OnScreenText(where=f"Card {number} headline", text=text)
        for number, text in enumerate(texts, start=1)
    ]
    return find_on_screen_fact_problems(shown, script_text=SCRIPT_TEXT, brief_text=BRIEF_TEXT)


# --- the word matching ------------------------------------------------------------------------


def test_words_are_lower_case_with_number_words_as_digits_and_no_thousands_commas() -> None:
    assert words_of("Four-stroke ENGINES made 2,335 homes") == [
        "4",
        "stroke",
        "engines",
        "made",
        "2335",
        "homes",
    ]


def test_a_source_says_one_in_ten_as_ten_percent_too() -> None:
    assert says(source_words_of("One in ten engines"), words_of("10%"))
    assert not says(words_of("One in ten engines"), words_of("10%"))


def test_a_plural_s_doesnt_matter_but_the_order_does() -> None:
    source = source_words_of("A piston moves in four strokes.")
    assert says(source, words_of("4 stroke"))
    assert not says(source, words_of("strokes four"))


def test_nothing_to_say_is_always_said() -> None:
    assert says(source_words_of("anything"), [])


# --- the check ----------------------------------------------------------------------------------


def test_text_said_in_the_script_or_the_brief_passes() -> None:
    assert problems("Four strokes", "4 billion kilowatt hours a year", "Nikolaus Otto") == []


def test_number_words_and_digits_match_both_ways() -> None:
    assert problems("4 strokes", "two valves", "Four-stroke engine") == []


def test_a_decimal_is_never_matched_without_its_point() -> None:
    assert problems("1.5%") == []
    assert problems("15%") == ['Card 1 headline "15%" isn\'t said in the script or the brief']


def test_one_in_ten_is_matched_as_ten_percent() -> None:
    assert problems("10%", "one in ten") == []


def test_one_in_ten_shown_in_its_own_words_matches_the_script() -> None:
    assert problems("One in ten engines") == []


def test_words_not_next_to_each_other_fail() -> None:
    assert problems("piston strokes") == [
        'Card 1 headline "piston strokes" isn\'t said in the script or the brief'
    ]


def test_each_text_not_said_is_one_plain_problem_naming_where_it_is() -> None:
    texts = [
        OnScreenText(where="Card 2 headline", text="Four strokes"),
        OnScreenText(where="Card 3 number", text="5 billion homes"),
        OnScreenText(where="Card 4 sub-line", text="built by Edison"),
    ]
    assert find_on_screen_fact_problems(texts, script_text=SCRIPT_TEXT, brief_text=BRIEF_TEXT) == [
        'Card 3 number "5 billion homes" isn\'t said in the script or the brief',
        'Card 4 sub-line "built by Edison" isn\'t said in the script or the brief',
    ]


def test_little_words_left_out_of_a_headline_still_match() -> None:
    """ "Why send water down" shortens "why send the water down": no claim changed."""
    assert (
        find_on_screen_fact_problems(
            [OnScreenText("Card 7 headline", "Why send water down")],
            script_text="But why send the water down at all?",
            brief_text="",
        )
        == []
    )


def test_leaving_out_a_little_word_never_hides_a_changed_claim() -> None:
    assert find_on_screen_fact_problems(
        [OnScreenText("Card 2 headline", "Dams are safe")],
        script_text="Dams are not always safe.",
        brief_text="",
    ) == ['Card 2 headline "Dams are safe" isn\'t said in the script or the brief']
