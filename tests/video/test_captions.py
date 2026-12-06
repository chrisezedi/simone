"""Word-by-word captions: built as a timeline (word -> show and hide times), never shown early."""

import itertools

import pytest

from simone.video.captions import (
    CAPTION_REVEAL_DELAY_SECONDS,
    CaptionGroup,
    build_caption_groups,
    is_emphasis_word,
)
from simone.video.frame_timing import FrameTime, FrameTimings
from simone.video.word_timing import TimedScriptWord, WordAlignment


def word(frame: int, text: str, start: float, end: float | None = None) -> TimedScriptWord:
    return TimedScriptWord(
        frame_number=frame, text=text, start=start, end=end or start + 0.25, heard="exactly"
    )


def spaced(frame: int, sentence: str, start: float, gap: float = 0.3) -> list[TimedScriptWord]:
    return [word(frame, text, start + i * gap) for i, text in enumerate(sentence.split())]


def exact(words: list[TimedScriptWord], total: float = 20.0) -> FrameTimings:
    frame_count = max(w.frame_number for w in words)
    starts = [0.0] + [
        next(w.start for w in words if w.frame_number == n) for n in range(2, frame_count + 1)
    ]
    ends = [*starts[1:], total]
    return FrameTimings(
        frames=[FrameTime(start=s, duration=e - s) for s, e in zip(starts, ends, strict=True)],
        total_seconds=total,
        method="word_timings",
        matched_share=1.0,
    )


def groups_for(
    words: list[TimedScriptWord], focal_y: dict[int, float] | None = None
) -> list[CaptionGroup]:
    alignment = WordAlignment(words=words, matched_share=1.0)
    return build_caption_groups(alignment, exact(words), focal_y or {})


class TestGrouping:
    def test_groups_hold_one_to_three_words_within_one_frame(self) -> None:
        words = spaced(1, "the grid failed again and again today", 0.0) + spaced(
            2, "lights out", 5.0
        )
        groups = groups_for(words)
        assert all(1 <= len(group.words) <= 3 for group in groups)
        assert all(len({w.frame_number for w in group.spoken_words}) == 1 for group in groups)
        assert [w.text for w in groups[-1].words] == ["lights", "out"]

    def test_a_group_ends_at_punctuation(self) -> None:
        groups = groups_for(spaced(1, "It failed. Then it rose.", 0.0))
        assert [[w.text for w in g.words] for g in groups] == [
            ["It", "failed."],
            ["Then", "it", "rose."],
        ]

    def test_a_group_ends_at_a_pause(self) -> None:
        words = [word(1, "wait", 0.0, 0.3), word(1, "for", 1.2), word(1, "it", 1.5)]
        groups = groups_for(words)
        assert [[w.text for w in g.words] for g in groups] == [["wait"], ["for", "it"]]

    def test_a_new_phrase_starts_a_new_group(self) -> None:
        groups = groups_for(spaced(1, "lions roar but tigers hiss", 0.0))
        assert [[w.text for w in g.words] for g in groups] == [
            ["lions", "roar"],
            ["but", "tigers", "hiss"],
        ]


class TestNeverEarly:
    @pytest.mark.parametrize("gap", [0.05, 0.2, 0.6])
    def test_no_word_shows_before_it_is_spoken(self, gap: float) -> None:
        words = spaced(1, "In 2023 Nigeria's grid collapsed 12 times", 0.4, gap)
        words += spaced(2, "and nobody knew why", 6.0, gap)
        for group in groups_for(words):
            for caption_word, spoken in zip(group.words, group.spoken_words, strict=True):
                assert caption_word.show_at >= spoken.start + CAPTION_REVEAL_DELAY_SECONDS - 1e-9
            assert group.show_at == group.words[0].show_at

    def test_one_group_at_a_time_and_each_goes_after_its_last_word(self) -> None:
        groups = groups_for(spaced(1, "one two three four five six seven", 0.0))
        for before, after in itertools.pairwise(groups):
            assert before.hide_at <= after.show_at
            assert before.hide_at > before.words[-1].show_at

    def test_the_spoken_word_is_highlighted_until_the_next_word_shows(self) -> None:
        group = groups_for(spaced(1, "big red cat", 1.0))[0]
        first, second, third = group.words
        assert first.highlight_until == second.show_at
        assert second.highlight_until == third.show_at
        assert third.highlight_until <= group.hide_at

    def test_rough_timing_has_no_captions(self) -> None:
        words = spaced(1, "hello there", 0.0)
        rough = FrameTimings(frames=[FrameTime(start=0.0, duration=2.0)], total_seconds=2.0)
        assert build_caption_groups(WordAlignment(words=words, matched_share=1.0), rough, {}) == []


class TestLook:
    @pytest.mark.parametrize(
        ("text", "previous", "expected"),
        [
            ("2023,", "In", True),
            ("12", "collapsed", True),
            ("Nigeria's", "In", True),
            ("Kenya.", "in", True),
            ("The", "failed.", False),  # a capital at the start of a sentence isn't a name
            ("The", None, False),
            ("grid", "the", False),
            ("I", "and", False),
            ("I'm", "and", False),
            ("I'll", "so", False),
        ],
    )
    def test_numbers_and_names_are_emphasised(
        self, text: str, previous: str | None, expected: bool
    ) -> None:
        assert is_emphasis_word(text, previous) is expected

    def test_captions_sit_low_unless_the_subject_is_in_the_lower_third(self) -> None:
        words = spaced(1, "one", 0.0) + spaced(2, "two", 3.0)
        groups = groups_for(words, focal_y={1: 0.5, 2: 0.8})
        assert [g.placement for g in groups] == ["low", "high"]

    def test_a_long_word_gets_a_smaller_font_so_it_fits_the_safe_box(self) -> None:
        short, long = groups_for(spaced(1, "cat.", 0.0) + spaced(2, "electrification", 3.0))
        assert long.font_px < short.font_px
        # room for each word's margins (0.1 em a side) and the spoken word's 1.08 highlight
        assert long.font_px * (0.66 * len("electrification") + 0.2) * 1.08 <= 768
