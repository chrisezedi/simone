"""Reading the test-topics file: rows by position, problems in plain words, never raises."""

import json
from datetime import date
from pathlib import Path

import pytest

from agents.research.evals.topics import (
    SEED,
    Problem,
    ReferenceFact,
    SplitName,
    TopicRow,
    TopicsFile,
    load_topics,
    parse_topics,
    split,
)

REAL_FILE = Path(__file__).resolve().parents[2] / "docs" / "dataset" / "simone-v1-topics.json"


def good_topic(**changes: object) -> dict[str, object]:
    topic: dict[str, object] = {
        "topic": "Why do cats knock things off tables?",
        "category": "evergreen_well_covered",
        "topic_type": "evergreen",
        "expected_status": "complete",
        "reference_facts": [{"fact": "Cats paw at objects.", "source": "https://example.org/a"}],
        "written_on": None,
        "notes": "Everyday behaviour.",
    }
    topic.update(changes)
    return topic


def file_text(topics: list[object], **changes: object) -> str:
    document: dict[str, object] = {
        "test_name": "Writing Test",
        "written_on": "2026-11-24",
        "total_topics": len(topics),
        "topics": topics,
    }
    document.update(changes)
    return json.dumps(document)


def parse_ok(text: str) -> TopicsFile:
    topics_file, problems = parse_topics(text)
    assert problems == []
    assert topics_file is not None
    return topics_file


def messages(problems: list[Problem]) -> list[str]:
    return [problem.message for problem in problems]


# --- the real file ---------------------------------------------------------------------------


def test_real_file_loads_thirty_rows_with_no_problems() -> None:
    topics_file, problems = load_topics(REAL_FILE)
    assert problems == []
    assert topics_file is not None
    assert topics_file.total_topics == 30
    assert topics_file.written_on == date(2026, 11, 24)
    assert len(topics_file.rows) == 30
    assert [row.position for row in topics_file.rows] == list(range(1, 31))
    assert topics_file.rows[0].topic == "Why do cats knock things off tables?"


def test_missing_file_is_a_problem_not_a_crash(tmp_path: Path) -> None:
    topics_file, problems = load_topics(tmp_path / "nope.json")
    assert topics_file is None
    assert len(problems) == 1
    assert problems[0].position is None
    assert problems[0].severity == "error"
    assert "nope.json" in problems[0].message


# --- good rows -------------------------------------------------------------------------------


def test_rows_keep_their_one_based_position() -> None:
    topics_file = parse_ok(file_text([good_topic(topic="A"), good_topic(topic="B")]))
    assert [(row.position, row.topic) for row in topics_file.rows] == [(1, "A"), (2, "B")]


def test_row_fields_are_read() -> None:
    row = parse_ok(file_text([good_topic(written_on="2026-11-20")])).rows[0]
    assert row == TopicRow(
        position=1,
        topic="Why do cats knock things off tables?",
        category="evergreen_well_covered",
        topic_type="evergreen",
        expected_status="complete",
        reference_facts=[
            ReferenceFact(fact="Cats paw at objects.", source="https://example.org/a")
        ],
        notes="Everyday behaviour.",
        written_on=date(2026, 11, 20),
    )


def test_text_fields_are_stripped() -> None:
    row = parse_ok(
        file_text(
            [
                good_topic(
                    topic="  Why?  ",
                    category=" current_fast_moving\n",
                    notes="\tnote ",
                    reference_facts=[{"fact": " a fact ", "source": " https://x.org "}],
                )
            ]
        )
    ).rows[0]
    assert row.topic == "Why?"
    assert row.category == "current_fast_moving"
    assert row.notes == "note"
    assert row.reference_facts == [ReferenceFact(fact="a fact", source="https://x.org")]


def test_null_written_on_is_none() -> None:
    assert parse_ok(file_text([good_topic(written_on=None)])).rows[0].written_on is None


def test_category_values_are_not_judged_here() -> None:
    row = parse_ok(file_text([good_topic(category="evergren_well_covered")])).rows[0]
    assert row.category == "evergren_well_covered"


def test_header_is_read() -> None:
    topics_file = parse_ok(file_text([good_topic()], test_name="  My Test ", total_topics=1))
    assert topics_file.test_name == "My Test"
    assert topics_file.written_on == date(2026, 11, 24)
    assert topics_file.total_topics == 1


# --- whole-file problems ---------------------------------------------------------------------


def test_invalid_json_is_one_whole_file_problem() -> None:
    topics_file, problems = parse_topics('{"topics": [')
    assert topics_file is None
    assert len(problems) == 1
    assert problems[0].position is None
    assert problems[0].severity == "error"
    assert "not valid JSON" in problems[0].message


def test_top_level_not_an_object() -> None:
    topics_file, problems = parse_topics("[1, 2]")
    assert topics_file is None
    assert [p.position for p in problems] == [None]
    assert "object" in problems[0].message


def test_topics_not_a_list() -> None:
    topics_file, problems = parse_topics(json.dumps({"test_name": "T", "topics": {"a": 1}}))
    assert topics_file is None
    assert [p.position for p in problems] == [None]
    assert "'topics'" in problems[0].message
    assert "list" in problems[0].message


def test_topics_missing() -> None:
    topics_file, problems = parse_topics(json.dumps({"test_name": "T"}))
    assert topics_file is None
    assert messages(problems) == ["missing field 'topics'"]


def test_bad_header_field_is_a_whole_file_problem() -> None:
    _, problems = parse_topics(file_text([good_topic()], total_topics="thirty"))
    assert [p.position for p in problems] == [None]
    assert "'total_topics'" in problems[0].message


def test_unknown_header_field() -> None:
    _, problems = parse_topics(file_text([good_topic()], author="me"))
    assert messages(problems) == ["unknown field 'author'"]


# --- per-topic problems ----------------------------------------------------------------------


def test_topic_missing_a_field() -> None:
    topic = good_topic()
    del topic["category"]
    topics_file, problems = parse_topics(file_text([good_topic(), topic]))
    assert problems == [
        Problem(position=2, severity="error", message="topic 2: missing field 'category'")
    ]
    assert topics_file is not None
    assert [row.position for row in topics_file.rows] == [1]


def test_topic_with_wrongly_typed_field() -> None:
    _, problems = parse_topics(file_text([good_topic(notes=42)]))
    assert [p.position for p in problems] == [1]
    assert problems[0].message.startswith("topic 1: field 'notes'")
    assert "text" in problems[0].message


def test_topic_with_unknown_field() -> None:
    _, problems = parse_topics(file_text([good_topic(colour="red")]))
    assert messages(problems) == ["topic 1: unknown field 'colour'"]


def test_bad_reference_fact_names_where_it_is() -> None:
    _, problems = parse_topics(
        file_text([good_topic(reference_facts=[{"fact": "ok", "source": "s"}, {"fact": "x"}])])
    )
    assert messages(problems) == ["topic 1: missing field 'reference_facts[2].source'"]


def test_topic_that_is_not_an_object() -> None:
    _, problems = parse_topics(file_text(["just a string"]))
    assert [p.position for p in problems] == [1]
    assert "object" in problems[0].message


def test_non_iso_date_is_a_problem() -> None:
    _, problems = parse_topics(file_text([good_topic(written_on="24/11/2026")]))
    assert [p.position for p in problems] == [1]
    assert "'written_on'" in problems[0].message
    assert "24/11/2026" in problems[0].message


def test_impossible_date_is_a_problem() -> None:
    _, problems = parse_topics(file_text([good_topic(written_on="2026-02-30")]))
    assert [p.position for p in problems] == [1]


def test_number_date_is_a_problem() -> None:
    _, problems = parse_topics(file_text([good_topic(written_on=20261124)]))
    assert [p.position for p in problems] == [1]


def test_one_topic_can_have_several_problems() -> None:
    topic = good_topic(colour="red", notes=1)
    del topic["topic"]
    _, problems = parse_topics(file_text([topic]))
    assert len(problems) == 3
    assert {p.position for p in problems} == {1}


def test_good_topics_still_load_beside_bad_ones() -> None:
    bad = good_topic()
    del bad["notes"]
    topics_file, problems = parse_topics(
        file_text([good_topic(topic="A"), bad, good_topic(topic="C"), good_topic(topic=7)])
    )
    assert [p.position for p in problems] == [2, 4]
    assert topics_file is not None
    assert [(row.position, row.topic) for row in topics_file.rows] == [(1, "A"), (3, "C")]


# --- split -----------------------------------------------------------------------------------

ALLOCATION = {
    "evergreen_well_covered": (8, 3, 3),
    "evergreen_contested": (3, 1, 1),
    "current": (3, 1, 1),
    "niche": (1, 1, 1),
    "designed_to_fail": (1, 1, 1),
}
SET_NAMES: tuple[SplitName, ...] = ("dev", "validation", "heldout")


def real_rows() -> list[TopicRow]:
    topics_file, problems = load_topics(REAL_FILE)
    assert problems == []
    assert topics_file is not None
    return topics_file.rows


def test_split_sizes_are_16_7_7() -> None:
    sets = split(real_rows())
    assert {name: len(rows) for name, rows in sets.items()} == {
        "dev": 16,
        "validation": 7,
        "heldout": 7,
    }


def test_split_follows_the_per_category_allocation() -> None:
    sets = split(real_rows())
    for category, counts in ALLOCATION.items():
        got = tuple(sum(1 for row in sets[name] if row.category == category) for name in SET_NAMES)
        assert got == counts, category


def test_split_covers_every_topic_once() -> None:
    rows = real_rows()
    sets = split(rows)
    placed = [row.position for name in SET_NAMES for row in sets[name]]
    assert sorted(placed) == [row.position for row in rows]


def test_split_is_deterministic() -> None:
    assert split(real_rows()) == split(real_rows())


def test_split_does_not_depend_on_file_order() -> None:
    rows = real_rows()
    forward = split(rows)
    backward = split(list(reversed(rows)))
    for name in SET_NAMES:
        assert sorted(r.topic for r in forward[name]) == sorted(r.topic for r in backward[name])


def test_split_uses_the_fixed_seed_by_default() -> None:
    assert SEED == 20261124
    assert split(real_rows()) == split(real_rows(), seed=SEED)


def test_a_different_seed_gives_a_different_split() -> None:
    assert split(real_rows(), seed=1) != split(real_rows())


def test_split_refuses_a_category_with_the_wrong_count() -> None:
    rows = [row for row in real_rows() if row.position != 25]  # drop one niche topic
    with pytest.raises(ValueError, match="niche"):
        split(rows)


def test_split_refuses_an_unknown_category() -> None:
    rows = [
        row.model_copy(update={"category": "evergreen"}) if row.position == 1 else row
        for row in real_rows()
    ]
    with pytest.raises(ValueError, match="'evergreen'"):
        split(rows)
