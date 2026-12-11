"""Aligning the script's words with the words speech-to-text heard (ADR 0037, amended)."""

import pytest

from agents.video.voice_transcript import SpokenWord
from agents.video.word_timing import (
    ScriptWord,
    align_script_with_transcript,
    normalised_word,
    script_words_of,
)


def heard(*words: tuple[str, float, float]) -> list[SpokenWord]:
    return [SpokenWord(text=text, start=start, end=end) for text, start, end in words]


def script(*frames: str) -> list[ScriptWord]:
    return script_words_of(list(frames))


class TestNormalisedWords:
    @pytest.mark.parametrize(
        ("written", "normal"),
        [
            ("Nigeria's", "nigerias"),
            ("2023,", "2023"),
            ("times.", "times"),
            ("1,000", "1000"),
            ("$1.5", "15"),
            ("40%", "40"),
            ("“Why", "why"),
            ("grid—and", "gridand"),
        ],
    )
    def test_case_and_punctuation_are_ignored(self, written: str, normal: str) -> None:
        assert normalised_word(written) == normal


class TestScriptWords:
    def test_each_word_knows_its_frame_and_punctuation_only_tokens_are_dropped(self) -> None:
        words = script_words_of(["The grid — failed.", "  ", "Again"])
        assert [(w.frame_number, w.text) for w in words] == [
            (1, "The"),
            (1, "grid"),
            (1, "failed."),
            (3, "Again"),
        ]


class TestAlignment:
    def test_words_heard_the_same_take_their_times(self) -> None:
        alignment = align_script_with_transcript(
            script("In 2023, Nigeria's grid", "collapsed 12 times."),
            heard(
                ("In", 0.0, 0.18),
                ("2023,", 0.18, 1.92),
                ("Nigeria's", 1.92, 2.66),
                ("grid", 2.66, 2.86),
                ("collapsed", 2.86, 3.34),
                ("12", 3.34, 3.64),
                ("times.", 3.64, 4.6),
            ),
        )
        assert alignment.matched_share == 1.0
        assert [(w.text, w.start, w.end, w.heard) for w in alignment.words][:3] == [
            ("In", 0.0, 0.18, "exactly"),
            ("2023,", 0.18, 1.92, "exactly"),
            ("Nigeria's", 1.92, 2.66, "exactly"),
        ]
        assert alignment.words[4].frame_number == 2

    def test_a_misheard_word_keeps_the_scripts_spelling_and_the_heard_words_time(self) -> None:
        alignment = align_script_with_transcript(
            script("Lions often have no manes."),
            heard(
                ("Lyons", 4.6, 5.1),
                ("often", 6.7, 7.02),
                ("have", 7.02, 7.32),
                ("no", 7.32, 7.52),
                ("mains.", 7.52, 8.16),
            ),
        )
        first, last = alignment.words[0], alignment.words[-1]
        assert (first.text, first.start, first.heard) == ("Lions", 4.6, "as_another_word")
        assert (last.text, last.start, last.heard) == ("manes.", 7.52, "as_another_word")
        assert alignment.matched_share == pytest.approx(3 / 5)

    def test_a_number_heard_as_words_is_timed_inside_the_time_those_words_took(self) -> None:
        alignment = align_script_with_transcript(
            script("It failed 12 times today"),
            heard(
                ("It", 0.0, 0.2),
                ("failed", 0.2, 0.6),
                ("twelve", 0.6, 1.0),
                ("whole", 1.0, 1.2),
                ("times", 1.2, 1.6),
                ("today", 1.6, 2.0),
            ),
        )
        number = alignment.words[2]
        assert number.text == "12"
        assert number.heard == "estimated"
        assert 0.6 <= number.start < 1.6
        assert alignment.words[3].start == 1.2  # "times" is still heard exactly

    def test_a_word_never_heard_shows_with_the_next_heard_word_never_before(self) -> None:
        alignment = align_script_with_transcript(
            script("the very big grid"),
            heard(("the", 0.0, 0.2), ("grid", 1.0, 1.4)),
        )
        very, big = alignment.words[1], alignment.words[2]
        assert (very.heard, very.start) == ("estimated", 1.0)
        assert (big.heard, big.start) == ("estimated", 1.0)

    def test_words_heard_but_not_in_the_script_are_ignored(self) -> None:
        alignment = align_script_with_transcript(
            script("Thank you"),
            heard(("Thank", 0.0, 0.3), ("you.", 0.3, 0.5), ("Thank", 5.0, 5.2), ("you", 5.2, 5.4)),
        )
        assert [w.start for w in alignment.words] == [0.0, 0.3]
        assert alignment.matched_share == 1.0

    def test_times_never_go_backwards(self) -> None:
        alignment = align_script_with_transcript(
            script("one two three four five six"),
            heard(("one", 0.0, 0.3), ("tree", 0.6, 0.9), ("five", 1.4, 1.6), ("six", 1.6, 2.0)),
        )
        starts = [w.start for w in alignment.words]
        assert starts == sorted(starts)

    def test_an_empty_transcript_matches_nothing(self) -> None:
        alignment = align_script_with_transcript(script("hello there"), [])
        assert alignment.matched_share == 0.0
