"""What the code does to a written draft's text: clean it up.

The rules a model can't be trusted to keep, so the code keeps them:
- ``<`` and ``>`` are removed, because YouTube refuses them;
- hashtag words are removed ("#lions", but not "#1", which is a ranking, not a tag);
- the title is one line, cut at a word to 100 characters;
- the description keeps its paragraphs and is cut at a sentence (or else a word) so that it fits
  5,000 characters together with the credits line and the blank line between them.
"""

import re
import unicodedata

TITLE_LIMIT = 100
DESCRIPTION_LIMIT = 5000
BLANK_LINE_BEFORE_CREDITS = "\n\n"
# Used when a topic has nothing left to show once its angle brackets are gone.
PLAIN_FALLBACK_TITLE = "Untitled video"

ANGLE_BRACKETS = re.compile(r"[<>]")
# One or more hashtags in a row ("#lions#tigers"), each a "#" followed by a letter: "#1" is a
# ranking, and a "#" inside a word ("C#", "page#top") is not a hashtag. The spaces before the
# hashtags are part of the match, so the clean-up can decide what to leave in their place.
HASHTAGS = re.compile(r"(?P<spaces_before>[ \t]*)(?<!\w)(?:#[^\W\d]\w*)+")
EMPTY_BRACKETS = re.compile(r"\(\s*\)|\[\s*\]|\{\s*\}")
PUNCTUATION_THAT_FOLLOWS_A_WORD = ",.;:!?)]}"
SENTENCE_END = re.compile(r"[.!?](?=\s|$)")


def _remove_control_characters(text: str) -> str:
    """The text without control characters (a NUL, a bell, an escape), which Postgres or YouTube
    refuse. White space such as newlines and tabs stays: later steps turn it into spaces and
    paragraph breaks."""
    return "".join(
        character
        for character in text
        if character.isspace() or unicodedata.category(character) != "Cc"
    )


def _remove_hashtags(text: str) -> str:
    """The text without hashtags, and without the space a removed hashtag would leave before
    punctuation ("roar #lions, then" -> "roar, then") or the empty brackets around one."""

    def what_to_leave_in_place_of(hashtags: re.Match[str]) -> str:
        next_character = text[hashtags.end() : hashtags.end() + 1]
        if next_character and next_character in PUNCTUATION_THAT_FOLLOWS_A_WORD:
            return ""
        return hashtags.group("spaces_before")

    return EMPTY_BRACKETS.sub("", HASHTAGS.sub(what_to_leave_in_place_of, text))


def _remove_unwanted_characters_and_hashtags(text: str) -> str:
    without_controls = _remove_control_characters(text)
    without_brackets = ANGLE_BRACKETS.sub("", without_controls)
    return _remove_hashtags(without_brackets)


def _tidy_one_line(text: str) -> str:
    """The text's words with single spaces between them."""
    return " ".join(text.split())


def _cut_at_a_word(text: str, limit: int) -> str:
    """The text cut to at most ``limit`` characters, at a word when it has one."""
    if len(text) <= limit:
        return text
    head = text[:limit]
    if text[limit] != " ":
        head = head.rpartition(" ")[0] or head
    return head.rstrip()


def clean_post_title(title: str) -> str:
    """The title as one tidy line of at most 100 characters, with no ``<``, ``>``, hashtags or
    control characters."""
    tidy_title = _tidy_one_line(_remove_unwanted_characters_and_hashtags(title))
    return _cut_at_a_word(tidy_title, TITLE_LIMIT)


def fallback_post_title_from_topic(topic: str) -> str:
    """The topic as a title for a post that has no written one yet: one tidy line cut at a word
    to 100 characters. Only ``<`` and ``>`` go, so "How #MeToo changed Hollywood" keeps its
    hashtag word. A topic with nothing left gets a plain title, because a title is never empty."""
    tidy_topic = _tidy_one_line(ANGLE_BRACKETS.sub("", topic))
    return _cut_at_a_word(tidy_topic, TITLE_LIMIT) or PLAIN_FALLBACK_TITLE


def _cut_at_a_sentence_or_word(text: str, limit: int) -> str:
    """The text cut to at most ``limit`` characters: at the last sentence end that fits when it
    keeps more than half the room, else at a word."""
    if len(text) <= limit:
        return text
    sentence_ends = [match.end() for match in SENTENCE_END.finditer(text) if match.end() <= limit]
    if sentence_ends and sentence_ends[-1] > limit // 2:
        return text[: sentence_ends[-1]].rstrip()
    return _cut_at_a_word(text, limit)


def clean_post_description(description: str, *, credits_line: str | None) -> str:
    """The description with each line as its own paragraph, no ``<``, ``>``, hashtags or control
    characters, cut so that it plus the blank line and the credits line (when there is one) fit
    5,000 characters."""
    lines = _remove_unwanted_characters_and_hashtags(description).splitlines()
    tidy_paragraphs = [_tidy_one_line(line) for line in lines]
    text = "\n\n".join(paragraph for paragraph in tidy_paragraphs if paragraph)
    room = DESCRIPTION_LIMIT
    if credits_line:
        room -= len(BLANK_LINE_BEFORE_CREDITS) + len(credits_line)
    return _cut_at_a_sentence_or_word(text, max(room, 0))
