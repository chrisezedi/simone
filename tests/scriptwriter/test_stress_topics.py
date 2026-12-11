"""Tests for loading the stress-test topics file (brief 2026-12-02, feature 1, task 1)."""

import json
from pathlib import Path

import pytest
from pydantic import JsonValue

from agents.scriptwriter.stress_topics import (
    ALL_STRESS_TOPIC_KINDS,
    StressTopicsFileError,
    load_stress_topics_file,
    make_stress_item_id,
    make_topic_slug,
)

REAL_STRESS_TOPICS_FILE = (
    Path(__file__).resolve().parents[2]
    / "docs"
    / "dataset"
    / "scriptwriter-stress-test-topics.json"
)


def one_topic_per_kind() -> list[JsonValue]:
    """A valid topic list: one topic for each of the seven kinds."""
    return [
        {
            "topic": f"Question number {position} about {kind}?",
            "kind": kind,
            "topic_type": "evergreen",
        }
        for position, kind in enumerate(ALL_STRESS_TOPIC_KINDS, start=1)
    ]


def write_topics_file(folder: Path, content: JsonValue) -> Path:
    path = folder / "stress-topics.json"
    path.write_text(json.dumps(content), encoding="utf-8")
    return path


def test_the_real_file_loads_with_14_topics_two_of_each_kind() -> None:
    stress_topics_file = load_stress_topics_file(REAL_STRESS_TOPICS_FILE)

    assert stress_topics_file.round == 1
    assert len(stress_topics_file.topics) == 14
    kinds_in_file = [topic.kind for topic in stress_topics_file.topics]
    assert set(kinds_in_file) == set(ALL_STRESS_TOPIC_KINDS)
    assert all(kinds_in_file.count(kind) == 2 for kind in ALL_STRESS_TOPIC_KINDS)
    assert stress_topics_file.topics[0].topic == (
        "How do mRNA vaccines teach your body to fight a virus?"
    )
    current_topics = [t for t in stress_topics_file.topics if t.topic_type == "current"]
    assert [t.kind for t in current_topics] == ["number_heavy_news", "number_heavy_news"]


def test_the_real_file_gives_every_topic_a_different_item_id() -> None:
    stress_topics_file = load_stress_topics_file(REAL_STRESS_TOPICS_FILE)

    item_ids = {
        make_stress_item_id(stress_topics_file.round, topic.topic)
        for topic in stress_topics_file.topics
    }

    assert len(item_ids) == 14


def test_a_valid_small_file_loads(tmp_path: Path) -> None:
    path = write_topics_file(tmp_path, {"round": 2, "topics": one_topic_per_kind()})

    stress_topics_file = load_stress_topics_file(path)

    assert stress_topics_file.round == 2
    assert len(stress_topics_file.topics) == 7


def test_a_duplicate_topic_is_rejected_even_with_different_case_and_spaces(
    tmp_path: Path,
) -> None:
    topics = one_topic_per_kind()
    topics.append(
        {
            "topic": "  question NUMBER 1   about technical_jargon? ",
            "kind": "many_steps",
            "topic_type": "evergreen",
        }
    )
    path = write_topics_file(tmp_path, {"round": 1, "topics": topics})

    with pytest.raises(StressTopicsFileError, match="duplicate topic") as error:
        load_stress_topics_file(path)

    assert "Question number 1 about technical_jargon?" in str(error.value)


def test_an_unknown_kind_is_rejected(tmp_path: Path) -> None:
    topics = one_topic_per_kind()
    topics.append(
        {"topic": "Why is the sky blue?", "kind": "easy_topic", "topic_type": "evergreen"}
    )
    path = write_topics_file(tmp_path, {"round": 1, "topics": topics})

    with pytest.raises(StressTopicsFileError, match="topic 8") as error:
        load_stress_topics_file(path)

    assert "kind" in str(error.value)


def test_a_bad_topic_type_is_rejected(tmp_path: Path) -> None:
    topics = one_topic_per_kind()
    topics.append({"topic": "Why is the sky blue?", "kind": "famous_topic", "topic_type": "old"})
    path = write_topics_file(tmp_path, {"round": 1, "topics": topics})

    with pytest.raises(StressTopicsFileError, match="topic 8") as error:
        load_stress_topics_file(path)

    assert "topic_type" in str(error.value)


def test_a_round_that_is_not_a_positive_whole_number_is_rejected(tmp_path: Path) -> None:
    path = write_topics_file(tmp_path, {"round": 0, "topics": one_topic_per_kind()})

    with pytest.raises(StressTopicsFileError, match="round"):
        load_stress_topics_file(path)


def test_a_kind_with_no_topics_is_reported_by_name(tmp_path: Path) -> None:
    topics: list[JsonValue] = [
        {"topic": f"Question about {kind}?", "kind": kind, "topic_type": "evergreen"}
        for kind in ALL_STRESS_TOPIC_KINDS
        if kind != "weak_evidence"
    ]
    path = write_topics_file(tmp_path, {"round": 1, "topics": topics})

    with pytest.raises(StressTopicsFileError, match="weak_evidence"):
        load_stress_topics_file(path)


def test_a_missing_file_is_reported(tmp_path: Path) -> None:
    missing_path = tmp_path / "nowhere.json"

    with pytest.raises(StressTopicsFileError, match="no such file"):
        load_stress_topics_file(missing_path)


def test_invalid_json_is_reported(tmp_path: Path) -> None:
    path = tmp_path / "broken.json"
    path.write_text('{"round": 1, "topics": [', encoding="utf-8")

    with pytest.raises(StressTopicsFileError, match="not valid JSON"):
        load_stress_topics_file(path)


@pytest.mark.parametrize(
    ("topic", "expected_slug"),
    [
        ("Why did the Titanic sink?", "why-did-the-titanic-sink"),
        (
            "How do mRNA vaccines teach your body to fight a virus?",
            "how-do-mrna-vaccines-teach-your",
        ),
        (
            "What is quantitative easing, and how does a central bank create money?",
            "what-is-quantitative-easing-and-how",
        ),
        ("  Is coffee   good or BAD for you?  ", "is-coffee-good-or-bad-for"),
        ("Don't panic: it's 2026!", "dont-panic-its-2026"),
    ],
)
def test_topic_slug_examples(topic: str, expected_slug: str) -> None:
    assert make_topic_slug(topic) == expected_slug


def test_item_id_joins_round_and_slug() -> None:
    assert (
        make_stress_item_id(1, "Why did the Titanic sink?") == "stress-r1-why-did-the-titanic-sink"
    )
