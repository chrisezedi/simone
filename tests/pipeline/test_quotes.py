"""Quote verification: pure code, exact containment after the R12 normalisations."""

import pytest

from simone.pipeline.extract import IdentifiedCandidate
from simone.pipeline.quotes import (
    MAX_WIDENED_CHARS,
    normalise,
    sentence_blocks,
    verify_all,
    verify_quote,
    widen_quote,
)
from simone.pipeline.search_stage import SourceDoc

SENTENCE = "People delay tasks because they want to avoid the bad feelings tied to them"


def u(code_point: int) -> str:
    return chr(code_point)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (f"{u(0xFB01)}nd {u(0x2460)}", "find 1"),  # NFKC: ligature and circled digit
        (f"it{u(0x2018)}s", "it's"),
        (f"it{u(0x2019)}s", "it's"),
        (f"a{u(0x201A)}b{u(0x201B)}c", "a'b'c"),
        (f"{u(0x201C)}hi{u(0x201D)}", '"hi"'),
        (f"a{u(0x201E)}b{u(0x201F)}c", 'a"b"c'),
        (
            f"a{u(0x2010)}b{u(0x2011)}c{u(0x2012)}d{u(0x2013)}e{u(0x2014)}f{u(0x2015)}g{u(0x2212)}h",
            "a-b-c-d-e-f-g-h",
        ),
        (f"wait{u(0x2026)}", "wait..."),
        (f"co{u(0x00AD)}operate", "cooperate"),
        (f"a{u(0x200B)}b{u(0x200C)}c{u(0x200D)}d{u(0xFEFF)}e", "abcde"),
        (f"a{u(0x00A0)}b{u(0x2003)}c{u(0x202F)}d", "a b c d"),
        ("a **bold** and *it* and __u__ and `code`", "a bold and it and u and code"),
        ("a \\*star\\* \\_u\\_ \\[x\\]", "a star u [x]"),
        ("see [the study](https://x.org/a?b=1) now", "see the study now"),
        ("claim[1] more[12] more[1, 2] more[1-3]", "claim more more more"),
        ("claim^1 more", "claim more"),
        ("a\n\n b\t\tc  d", "a b c d"),
        ("  padded  ", "padded"),
        ("The Start Of Sentence", "the Start Of Sentence"),
    ],
)
def test_normalise_rules(raw: str, expected: str) -> None:
    assert normalise(raw) == expected


def test_normalise_does_not_lowercase_later_words() -> None:
    assert normalise("Alpha Beta") == "alpha Beta"


def test_normalise_empty() -> None:
    assert normalise("   ") == ""


def check(quote: str, source: str) -> str:
    return verify_quote(quote, source).reason


def test_exact_match() -> None:
    result = verify_quote(SENTENCE, f"Intro. {SENTENCE}. Outro.")
    assert result.ok is True
    assert result.reason == "ok"


def test_match_across_line_break() -> None:
    assert (
        check(
            SENTENCE,
            "Intro. People delay tasks because\nthey want to avoid the bad "
            "feelings tied to them. Outro.",
        )
        == "ok"
    )


def test_curly_vs_straight_quotes() -> None:
    quote = (
        f"People say it{u(0x2019)}s hard to start because they fear "
        f"{u(0x201C)}failing{u(0x201D)} at it"
    )
    source = 'People say it\'s hard to start because they fear "failing" at it.'
    assert check(quote, source) == "ok"


def test_em_dash_vs_hyphen() -> None:
    quote = "Procrastination is self-harm — a short-term mood repair that costs us later"
    source = "Procrastination is self-harm - a short-term mood repair that costs us later."
    assert check(quote, source) == "ok"


def test_markdown_bold_in_source_only() -> None:
    source = "People delay tasks because they **want to avoid** the bad feelings tied to them."
    assert check(SENTENCE, source) == "ok"


def test_link_in_source_shown_as_text_in_quote() -> None:
    source = (
        "People delay tasks because they want to avoid "
        "[the bad feelings](https://a.org/x) tied to them."
    )
    assert check(SENTENCE, source) == "ok"


def test_footnote_marker_in_source_only() -> None:
    source = "People delay tasks because they want to avoid the bad feelings[3] tied to them."
    assert check(SENTENCE, source) == "ok"


def test_footnote_marker_in_quote_only() -> None:
    quote = "People delay tasks because they want to avoid the bad feelings[3, 4] tied to them"
    assert check(quote, f"Intro. {SENTENCE}.") == "ok"


def test_first_letter_case_ignored() -> None:
    quote = "people delay tasks because they want to avoid the bad feelings tied to them"
    assert check(quote, f"Intro. {SENTENCE}.") == "ok"


def test_later_word_case_matters() -> None:
    quote = "People delay tasks because they want to avoid the Bad feelings tied to them"
    assert check(quote, f"Intro. {SENTENCE}.") == "not_found"


def test_seven_words_is_too_short() -> None:
    result = verify_quote("People delay tasks because they want to", SENTENCE)
    assert (result.ok, result.reason) == (False, "too_short")


def test_eight_words_is_long_enough() -> None:
    assert check("People delay tasks because they want to avoid", SENTENCE) == "ok"


def test_stitched_quote_is_not_found() -> None:
    source = f"{SENTENCE}. Many unrelated words sit here in between. Then comes the end of it all."
    quote = f"{SENTENCE}. Then comes the end of it all."
    assert check(quote, source) == "not_found"


def test_ellipsis_bridging_a_gap_is_not_found() -> None:
    source = "People delay tasks because they want to avoid. Filler sits here. The bad feelings."
    quote = "People delay tasks because they want to avoid ... the bad feelings."
    assert check(quote, source) == "not_found"


def test_paraphrase_is_not_found() -> None:
    quote = "Folks put off chores since they would rather dodge the unpleasant emotions linked"
    assert check(quote, SENTENCE) == "not_found"


def test_quote_containing_closing_source_tag_verified_against_original() -> None:
    text = "He wrote: the page said </source> and then people delay tasks for many reasons."
    quote = "the page said </source> and then people delay tasks for many reasons."
    assert check(quote, text) == "ok"


def doc(source_id: str, text: str) -> SourceDoc:
    return SourceDoc(source_id, "T", "https://x.org", "x.org", None, None, text)


def claim(cid: str, source_id: str, quote: str) -> IdentifiedCandidate:
    return IdentifiedCandidate(cid, source_id, f"fact {cid}", quote, False)


def test_verify_all_keeps_ok_claims_and_records_drops() -> None:
    sources = [
        doc("S1", f"Intro. {SENTENCE}."),
        doc("S2", "Nothing relevant here at all."),
        doc("S3", "x"),
    ]
    claims = [
        claim("C1", "S1", SENTENCE),
        claim("C2", "S1", "this quote does not exist in the source at all ok"),
        claim("C3", "S2", "too short"),
        claim("C4", "S1", SENTENCE),
        claim("C5", "S9", SENTENCE),
    ]
    result = verify_all(claims, sources)
    assert [c.id for c in result.claims] == ["C1", "C4"]
    assert [(d.id, d.source_id, d.reason) for d in result.dropped] == [
        ("C2", "S1", "not_found"),
        ("C3", "S2", "too_short"),
        ("C5", "S9", "not_found"),
    ]
    assert result.dropped[0].quote == "this quote does not exist in the source at all ok"
    assert result.drop_rates == {"S1": 1 / 3, "S2": 1.0, "S3": None}


# --- widening a verified quote to its whole sentence(s) --------------------------------------

BEES = "Honey bees can see ultraviolet light patterns on many flowers that humans cannot see."


def widened(quote: str, source: str) -> str:
    result = widen_quote(quote, source)
    assert verify_quote(result, source).ok  # the widened quote still passes the quote check
    return result


def test_source_lines_join_to_the_normalised_source() -> None:
    source = "## Vision\n\nHoney  bees **see** UV.\n- Bees [dance](https://x.org) to share.\n"
    assert normalise(" ".join(sentence_blocks(source))) == normalise(source)


def test_fragment_at_the_start_of_a_sentence_is_widened_to_the_sentence() -> None:
    source = f"Intro text. {BEES} Other text follows here."
    assert widened("Honey bees can see ultraviolet light patterns on many flowers", source) == BEES


def test_fragment_in_the_middle_keeps_the_qualifiers_on_both_sides() -> None:
    sentence = (
        "In laboratory tests, honey bees can see ultraviolet light patterns on flowers, "
        "researchers say."
    )
    source = f"Bees are insects. {sentence} They also dance."
    assert widened("honey bees can see ultraviolet light patterns on flowers", source) == sentence


def test_fragment_at_the_end_of_a_sentence() -> None:
    source = f"Intro text. {BEES} Other text."
    assert widened(
        "ultraviolet light patterns on many flowers that humans cannot see.", source
    ) == (BEES)


def test_quote_spanning_two_sentences_is_widened_to_both() -> None:
    second = "Their eyes have five lenses and two of them are simple ocelli on top."
    source = f"Intro text. {BEES} {second} Last one."
    quote = "flowers that humans cannot see. Their eyes have five lenses and two"
    assert widened(quote, source) == f"{BEES} {second}"


def test_abbreviation_does_not_end_a_sentence() -> None:
    sentence = "Dr. Smith said that honey bees, e.g. workers, can see ultraviolet light."
    source = f"Intro text. {sentence} More."
    assert widened("Smith said that honey bees, e.g. workers, can see", source) == sentence


def test_decimal_number_does_not_end_a_sentence() -> None:
    sentence = "The average worker bee weighs 0.1 grams and lives about six weeks in summer."
    source = f"Intro text. {sentence} More."
    assert widened("grams and lives about six weeks in summer", source) == sentence


def test_whole_sentence_is_unchanged() -> None:
    source = f"Intro text. {BEES} More."
    assert widen_quote(BEES, source) == BEES


def test_sentence_missing_only_its_full_stop_is_unchanged() -> None:
    source = f"Intro text. {BEES} More."
    assert widen_quote(BEES[:-1], source) == BEES[:-1]


def test_over_the_cap_is_unchanged() -> None:
    long_sentence = "Honey bees can see ultraviolet light " + "and many other things " * 40 + "too."
    source = f"Intro. {long_sentence} More."
    quote = "Honey bees can see ultraviolet light and many other things"
    assert len(long_sentence) > MAX_WIDENED_CHARS
    assert widen_quote(quote, source) == quote


def test_newline_and_list_marker_are_sentence_boundaries() -> None:
    source = (
        "## How bees see\nHoney bees can see ultraviolet light patterns on many flowers\n"
        "- Bees dance to tell other bees where the flowers are\n"
    )
    assert widened("can see ultraviolet light patterns on many flowers", source) == (
        "Honey bees can see ultraviolet light patterns on many flowers"
    )
    assert widened("dance to tell other bees where the flowers are", source) == (
        "Bees dance to tell other bees where the flowers are"
    )


def test_closing_quote_after_the_full_stop_is_kept() -> None:
    sentence = 'The keeper said "honey bees can see ultraviolet light on flowers."'
    source = f"Intro. {sentence} More."
    assert widened("honey bees can see ultraviolet light on flowers", source) == sentence


def test_widened_text_is_the_normalised_source_with_its_capital_kept() -> None:
    source = f"Intro. In {u(0x201C)}lab{u(0x201D)} tests, honey bees can see ultraviolet light."
    assert widened("honey bees can see ultraviolet light", source) == (
        'In "lab" tests, honey bees can see ultraviolet light.'
    )


def test_quote_across_lines_is_unchanged() -> None:
    source = "Intro. People delay tasks because\nthey want to avoid the bad feelings tied to them."
    quote = "delay tasks because they want to avoid the bad feelings"
    assert widen_quote(quote, source) == quote


def test_verify_all_widens_kept_quotes_and_counts_them() -> None:
    sources = [doc("S1", f"Intro text. {BEES} Other text.")]
    claims = [
        claim("C1", "S1", "Honey bees can see ultraviolet light patterns on many flowers"),
        claim("C2", "S1", BEES),
    ]
    result = verify_all(claims, sources)
    assert [c.quote for c in result.claims] == [BEES, BEES]
    assert result.widened == ["C1"]
