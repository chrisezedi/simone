"""The code's clean-up of a draft's title and description."""

import pytest

from agents.publisher.post_draft_clean_up import (
    BLANK_LINE_BEFORE_CREDITS,
    DESCRIPTION_LIMIT,
    TITLE_LIMIT,
    clean_post_description,
    clean_post_title,
    fallback_post_title_from_topic,
)


def test_angle_brackets_are_removed_from_the_title() -> None:
    assert clean_post_title("Why <b>lions</b> roar") == "Why blions/b roar"


def test_hashtag_words_are_removed_but_a_number_sign_before_a_digit_stays() -> None:
    assert clean_post_title("The #1 mystery #Lions #shorts of Kenya") == "The #1 mystery of Kenya"


def test_the_title_is_one_line_with_single_spaces() -> None:
    assert clean_post_title("  Why\n lions   roar  ") == "Why lions roar"


def test_a_short_title_is_left_alone() -> None:
    assert clean_post_title("Why lions roar") == "Why lions roar"


def test_a_long_title_is_cut_at_a_word_to_at_most_100_characters() -> None:
    long_title = "word " * 40
    cleaned = clean_post_title(long_title)
    assert len(cleaned) <= TITLE_LIMIT
    assert cleaned == "word " * 19 + "word"


def test_a_long_title_without_spaces_is_cut_at_the_limit() -> None:
    assert len(clean_post_title("x" * 300)) == TITLE_LIMIT


def test_a_title_of_exactly_100_characters_is_kept() -> None:
    title = "a" * TITLE_LIMIT
    assert clean_post_title(title) == title


def test_the_description_keeps_its_paragraphs_and_loses_brackets_and_hashtags() -> None:
    raw = "First <i>paragraph</i>.  #lions\n\nSecond paragraph #travel here.\n\n\n\nThird."
    cleaned = clean_post_description(raw, credits_line=None)
    assert cleaned == "First iparagraph/i.\n\nSecond paragraph here.\n\nThird."


def test_a_short_description_is_left_alone() -> None:
    assert clean_post_description("One. Two.", credits_line=None) == "One. Two."


def test_a_long_description_is_cut_at_a_sentence_to_fit_with_the_credits_line() -> None:
    credits_line = "Photos edited, credited on screen. Licences: https://example.org/by/4.0/"
    sentence = "This is a sentence of normal length. "
    raw = sentence * 200
    cleaned = clean_post_description(raw, credits_line=credits_line)
    assert cleaned.endswith("normal length.")
    assert len(cleaned) + len("\n\n") + len(credits_line) <= DESCRIPTION_LIMIT
    assert len(cleaned) > DESCRIPTION_LIMIT - 200


def test_a_long_description_with_no_sentence_end_is_cut_at_a_word() -> None:
    cleaned = clean_post_description("word " * 2000, credits_line=None)
    assert len(cleaned) <= DESCRIPTION_LIMIT
    assert cleaned.endswith("word")


def test_a_description_that_just_fits_with_its_credits_line_is_kept() -> None:
    credits_line = "C" * 100
    room = DESCRIPTION_LIMIT - len(credits_line) - 2
    description = "a" * room
    assert clean_post_description(description, credits_line=credits_line) == description


# --- a full stop right at the limit -------------------------------------------------------------


def room_for_description(credits_line: str | None) -> int:
    if not credits_line:
        return DESCRIPTION_LIMIT
    return DESCRIPTION_LIMIT - len(BLANK_LINE_BEFORE_CREDITS) - len(credits_line)


@pytest.mark.parametrize("credits_line", [None, "Photos edited, credited on screen."])
def test_a_full_stop_just_past_the_limit_never_makes_the_description_too_long(
    credits_line: str | None,
) -> None:
    room = room_for_description(credits_line)
    for stop_index in (room - 1, room, room + 1):
        text = "a" * stop_index + ". Next sentence continues here."
        cleaned = clean_post_description(text, credits_line=credits_line)
        assert len(cleaned) <= room, stop_index


@pytest.mark.parametrize("credits_line", [None, "Photos edited, credited on screen."])
def test_a_full_stop_that_ends_exactly_at_the_limit_is_kept(credits_line: str | None) -> None:
    room = room_for_description(credits_line)
    text = "a" * (room - 1) + ". Next sentence."
    assert clean_post_description(text, credits_line=credits_line) == "a" * (room - 1) + "."


def test_a_full_stop_inside_a_number_at_the_limit_is_not_a_sentence_end() -> None:
    text = "word " * 900 + "x" * 480 + "3.5 more words follow"
    room = room_for_description(None)
    assert len(text[:room]) == room
    cleaned = clean_post_description(text, credits_line=None)
    assert len(cleaned) <= room
    assert not cleaned.endswith("3.")


# --- every cut, one short of the limit, at it, and one over --------------------------------------


@pytest.mark.parametrize("length", [TITLE_LIMIT - 1, TITLE_LIMIT, TITLE_LIMIT + 1])
def test_the_title_cut_at_one_under_exact_and_one_over_the_limit(length: int) -> None:
    without_spaces = clean_post_title("t" * length)
    assert len(without_spaces) == min(length, TITLE_LIMIT)
    with_words = clean_post_title(("ab " * 60)[:length].strip())
    assert len(with_words) <= TITLE_LIMIT
    assert not with_words.endswith(" ")


@pytest.mark.parametrize("credits_line", [None, "Photos edited, credited on screen."])
@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_the_description_cut_at_one_under_exact_and_one_over_the_room(
    credits_line: str | None, offset: int
) -> None:
    room = room_for_description(credits_line)
    one_word = clean_post_description("d" * (room + offset), credits_line=credits_line)
    assert len(one_word) == min(room + offset, room)
    sentences = ("Lions sleep. " * 600)[: room + offset].strip()
    cut_sentences = clean_post_description(sentences, credits_line=credits_line)
    assert len(cut_sentences) <= room
    words = clean_post_description(("word " * 2000)[: room + offset], credits_line=credits_line)
    assert len(words) <= room


# --- the topic as a fallback title ---------------------------------------------------------------


def test_the_fallback_title_keeps_hashtag_words() -> None:
    assert fallback_post_title_from_topic("How #MeToo changed Hollywood") == (
        "How #MeToo changed Hollywood"
    )


def test_the_fallback_title_loses_only_angle_brackets_and_extra_spaces() -> None:
    assert fallback_post_title_from_topic("  why <b>cats</b>\n purr ") == "why bcats/b purr"


def test_a_long_fallback_title_is_cut_at_a_word_to_100_characters() -> None:
    title = fallback_post_title_from_topic("meow " * 60)
    assert len(title) <= TITLE_LIMIT
    assert title == "meow " * 19 + "meow"


def test_a_topic_of_only_angle_brackets_still_gives_a_title() -> None:
    title = fallback_post_title_from_topic("<>")
    assert title
    assert "<" not in title and ">" not in title


def test_a_blank_topic_still_gives_a_title() -> None:
    assert fallback_post_title_from_topic("   ")


# --- hashtags -------------------------------------------------------------------------------------


def test_joined_hashtags_are_all_removed() -> None:
    assert clean_post_title("Lions #lions#tigers roar") == "Lions roar"
    assert clean_post_description("Lions #lions#tigers roar.", credits_line=None) == "Lions roar."


def test_a_hashtag_in_brackets_is_removed_with_its_brackets() -> None:
    assert clean_post_description("Lions roar (#lions) loudly.", credits_line=None) == (
        "Lions roar loudly."
    )
    assert clean_post_description("Lions roar [#lions #big] loudly.", credits_line=None) == (
        "Lions roar loudly."
    )


def test_a_removed_hashtag_leaves_no_space_before_punctuation() -> None:
    assert clean_post_description("Lions roar #lions, then sleep #zzz.", credits_line=None) == (
        "Lions roar, then sleep."
    )
    assert clean_post_title("Lions roar #lions!") == "Lions roar!"


def test_a_number_sign_before_a_digit_or_inside_a_word_stays() -> None:
    assert clean_post_title("The #1 lion at C#5 and page#section") == (
        "The #1 lion at C#5 and page#section"
    )


# --- control characters --------------------------------------------------------------------------


def test_a_nul_and_other_control_characters_are_removed_from_the_title_and_description() -> None:
    assert clean_post_title("Why\x00 lions\x07 roar") == "Why lions roar"
    cleaned = clean_post_description("First\x00 line.\n\nSecond\x1b line.", credits_line=None)
    assert cleaned == "First line.\n\nSecond line."


def test_a_tab_between_words_is_still_a_space() -> None:
    assert clean_post_title("Why\tlions roar") == "Why lions roar"


# --- paragraphs ---------------------------------------------------------------------------------


def test_any_newline_starts_a_new_paragraph() -> None:
    cleaned = clean_post_description("One.\nTwo.\r\nThree.\n\n\nFour.", credits_line=None)
    assert cleaned == "One.\n\nTwo.\n\nThree.\n\nFour."
