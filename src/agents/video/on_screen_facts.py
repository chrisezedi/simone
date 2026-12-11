"""The on-screen fact check: every piece of text shown on screen must be said in the script or
the brief (free code, no model).

Both sides are cut into normalised words and a text passes when its words appear, in order
and next to each other, in the script or the brief:
- case and punctuation don't matter ("1/10 OF THE SPACE" = "1/10 of the space.");
- number words are digits ("four" = "4", "four-stroke" = "4 stroke");
- "one in ten" in the script or the brief also counts as "10%";
- a plural "s" doesn't matter ("4 strokes" = "four stroke");
- a decimal point is kept, so "1.5%" never matches "15%".

The card video checks its cards' words with ``find_on_screen_fact_problems``.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

__all__ = [
    "OnScreenText",
    "find_on_screen_fact_problems",
    "says",
    "source_words_of",
    "words_of",
]

_NUMBER_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
    "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100, "thousand": 1000,
}  # fmt: skip
_WORD = re.compile(r"\d+(?:[.,/]\d+)*%?|[a-z]+")
_ONE_IN_N = re.compile(r"\b(?:one|1) in (\w+)\b")


@dataclass(frozen=True)
class OnScreenText:
    """One piece of text shown on screen, and where it is (e.g. "Card 3 headline"), so a
    problem can say which one."""

    where: str
    text: str


def words_of(text: str) -> list[str]:
    """The text's words, lower case, with number words as digits and thousands commas gone."""
    words: list[str] = []
    for token in _WORD.findall(text.lower()):
        if token in _NUMBER_WORDS:
            words.append(str(_NUMBER_WORDS[token]))
        elif token[0].isdigit():
            words.append(re.sub(r"(?<=\d),(?=\d{3}\b)", "", token))
        else:
            words.append(token)
    return words


def source_words_of(text: str) -> list[str]:
    """The words of a source (the script or the brief), with "10%" added after each "one in
    ten", so on-screen text saying "10%" can match it."""
    return words_of(_with_percent_forms(text))


def says(source_words: list[str], wanted_words: list[str]) -> bool:
    """True when the wanted words appear in the source, in order and next to each other (a
    plural "s" aside). Nothing wanted is always said."""
    if not wanted_words:
        return True
    wanted = [_without_plural_s(word) for word in wanted_words]
    have = [_without_plural_s(word) for word in source_words]
    width = len(wanted)
    return any(have[start : start + width] == wanted for start in range(len(have) - width + 1))


def find_on_screen_fact_problems(
    on_screen_texts: Sequence[OnScreenText], *, script_text: str, brief_text: str
) -> list[str]:
    """One plain sentence per on-screen text that neither the script nor the brief says."""
    # Each source as written and with its percent forms ("one in ten" and "10%"), so a card can
    # show either form.
    sources = [
        words
        for text in (script_text, brief_text)
        for words in (words_of(text), source_words_of(text))
    ]
    return [
        f'{shown.where} "{shown.text}" isn\'t said in the script or the brief'
        for shown in on_screen_texts
        if not any(says(source, words_of(shown.text)) for source in sources)
        and not any(
            says(_without_little_words(source), _without_little_words(words_of(shown.text)))
            for source in sources
        )
    ]


# Words a short headline may leave out without changing what is claimed ("Why send water down"
# for "why send the water down"). Never "not", "no", numbers or any word that carries meaning.
_LITTLE_WORDS = frozenset({"the", "a", "an", "of", "its", "their", "that"})


def _without_little_words(words: list[str]) -> list[str]:
    return [word for word in words if word not in _LITTLE_WORDS]


def _with_percent_forms(text: str) -> str:
    """Add "10%" after "one in ten", so a text saying "10%" can match it."""

    def add_percent(found: re.Match[str]) -> str:
        whole = found.group(1)
        number = _NUMBER_WORDS.get(whole) if not whole.isdigit() else int(whole)
        if not number:
            return found.group(0)
        return f"{found.group(0)} {100 / number:g}%"

    return _ONE_IN_N.sub(add_percent, text.lower())


def _without_plural_s(word: str) -> str:
    """A plural "s" on a word doesn't matter ("strokes" = "stroke")."""
    if word.isalpha() and len(word) > 3 and word.endswith("s"):
        return word[:-1]
    return word
