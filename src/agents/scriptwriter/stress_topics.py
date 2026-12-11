"""Load and check ``docs/dataset/scriptwriter-stress-test-topics.json``, the stress-test topics.

Why (ADR 0026): the judges need real scriptwriter failures, so Simone is run on hard topics
chosen to push "easy to understand" and grounding. Each topic has a kind (what makes it hard)
so results can be read per kind later. This file is kept apart from Simone's own topics file:
it has no reference facts and no split.

Unlike Simone's topics loader, a bad file is never half-loaded: any problem raises
``StressTopicsFileError``, because a missing or doubled topic would quietly change the dataset.
"""

import json
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, PositiveInt, ValidationError

StressTopicKind = Literal[
    "technical_jargon",
    "many_steps",
    "it_depends",
    "famous_topic",
    "weak_evidence",
    "disputed_claims",
    "number_heavy_news",
]

# The same seven kinds as StressTopicKind, in the order the topics file lists them.
ALL_STRESS_TOPIC_KINDS: tuple[StressTopicKind, ...] = (
    "technical_jargon",
    "many_steps",
    "it_depends",
    "famous_topic",
    "weak_evidence",
    "disputed_claims",
    "number_heavy_news",
)

STRESS_ITEM_ID_PREFIX = "stress-r"
MAX_WORDS_IN_TOPIC_SLUG = 6


class StressTopicsFileError(Exception):
    """The stress topics file can't be used; the message names the problem and is safe to print."""


class StressTopic(BaseModel):
    """One hard topic for Simone to research."""

    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, str_strip_whitespace=True)

    topic: str
    kind: StressTopicKind
    topic_type: Literal["evergreen", "current"]


class StressTopicsFile(BaseModel):
    """The whole file: which round of stress testing it is, and its topics in file order."""

    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    round: PositiveInt
    topics: list[StressTopic]


def make_topic_slug(topic: str) -> str:
    """Turn a topic into a short, stable slug for item IDs: its first few words, lowercase.

    Apostrophes are dropped ("don't" becomes "dont") and any other punctuation splits words.
    """
    without_apostrophes = topic.lower().replace("'", "")
    words = re.findall(r"[a-z0-9]+", without_apostrophes)
    return "-".join(words[:MAX_WORDS_IN_TOPIC_SLUG])


def make_stress_item_id(round_number: int, topic: str) -> str:
    """The fixed Langfuse item ID of one stress topic, e.g. ``stress-r1-why-did-the-titanic-sink``.

    Fixed so that uploading the topics again updates the same items instead of adding copies.
    """
    return f"{STRESS_ITEM_ID_PREFIX}{round_number}-{make_topic_slug(topic)}"


def load_stress_topics_file(path: Path) -> StressTopicsFile:
    """Read the file at ``path`` and check it. Raises ``StressTopicsFileError`` on any problem."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise StressTopicsFileError(f"could not read {path}: no such file") from None
    except (OSError, UnicodeDecodeError) as error:
        raise StressTopicsFileError(f"could not read {path}: {error}") from None

    try:
        file_content: object = json.loads(text)
    except json.JSONDecodeError as error:
        raise StressTopicsFileError(
            f"{path} is not valid JSON (line {error.lineno}, column {error.colno}: {error.msg})"
        ) from None

    try:
        stress_topics_file = StressTopicsFile.model_validate(file_content)
    except ValidationError as error:
        raise StressTopicsFileError(
            f"{path} has the wrong shape: {describe_validation_errors(error)}"
        ) from None

    check_topics_are_unique(stress_topics_file)
    check_every_kind_is_used(stress_topics_file)
    return stress_topics_file


def describe_validation_errors(error: ValidationError) -> str:
    """One line per pydantic error, naming topics by their 1-based position in the file."""
    descriptions: list[str] = []
    for detail in error.errors():
        location = detail["loc"]
        if len(location) >= 2 and location[0] == "topics" and isinstance(location[1], int):
            field_name = ".".join(str(part) for part in location[2:]) or "the topic"
            where = f"topic {location[1] + 1}, field '{field_name}'"
        else:
            where = "field '" + ".".join(str(part) for part in location) + "'"
        descriptions.append(f"{where}: {detail['msg']}")
    return "; ".join(descriptions)


def check_topics_are_unique(stress_topics_file: StressTopicsFile) -> None:
    """Reject two topics that differ only in case or spacing, or that would share an item ID."""
    first_topic_by_normalised_text: dict[str, str] = {}
    first_topic_by_item_id: dict[str, str] = {}
    for stress_topic in stress_topics_file.topics:
        normalised_text = " ".join(stress_topic.topic.lower().split())
        if normalised_text in first_topic_by_normalised_text:
            first_topic = first_topic_by_normalised_text[normalised_text]
            raise StressTopicsFileError(f'duplicate topic "{first_topic}"')
        first_topic_by_normalised_text[normalised_text] = stress_topic.topic

        item_id = make_stress_item_id(stress_topics_file.round, stress_topic.topic)
        if item_id in first_topic_by_item_id:
            first_topic = first_topic_by_item_id[item_id]
            raise StressTopicsFileError(
                f'topics "{first_topic}" and "{stress_topic.topic}" would share the item ID '
                f'"{item_id}"; reword one of them'
            )
        first_topic_by_item_id[item_id] = stress_topic.topic


def check_every_kind_is_used(stress_topics_file: StressTopicsFile) -> None:
    """Every kind needs at least one topic, or results for that kind would silently be missing."""
    kinds_used = {stress_topic.kind for stress_topic in stress_topics_file.topics}
    unused_kinds = [kind for kind in ALL_STRESS_TOPIC_KINDS if kind not in kinds_used]
    if unused_kinds:
        raise StressTopicsFileError(f"no topic of kind {', '.join(unused_kinds)}")
