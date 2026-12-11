"""Building one judge's fixed test set from the answer key's grades (ADR 0029)."""

import json
from datetime import UTC, datetime

from pydantic import JsonValue

from agents.scriptwriter.answer_key import AnswerKeyScore, ScoreSubject, find_answer_key_score_name
from agents.scriptwriter.brief_to_model_input import UNREADABLE_TOPIC
from agents.scriptwriter.judge_test_set import (
    GradedScriptSource,
    build_judge_test_set,
    build_judge_test_set_name,
    find_highest_set_number,
    read_set_number,
)

HOOK_SET_NAME = "scriptwriter/judges/hook_grabs_attention/set-1"
EASY_SET_NAME = "scriptwriter/judges/easy_to_understand/set-1"
FAILED_SCRIPT_OUTPUT: JsonValue = {"status": "error", "error_detail": "out of credits"}


def make_frame(frame_name: str) -> dict[str, JsonValue]:
    return {
        "title": f"{frame_name} title",
        "duration_seconds": 4.0,
        "scene": f"{frame_name} scene",
        "voiceover": f"{frame_name} voiceover",
        "on_screen_text": f"{frame_name} on-screen text",
        "facts": ["C1"],
    }


def make_saved_script_output() -> dict[str, JsonValue]:
    """A version 1 script's output, as the scriptwriter task saved it."""
    return {
        "status": "ok",
        "script": {
            "message": "the message",
            "arc": "the arc",
            "frames": [make_frame("first"), make_frame("second"), make_frame("third")],
        },
        "storyboard_markdown": "# storyboard",
    }


def make_score(
    trace_id: str,
    *,
    grade: str,
    comment: str | None = None,
    graded_by: str | None = "gemini",
    source: str = "API",
) -> AnswerKeyScore:
    metadata: dict[str, JsonValue] | None = None if graded_by is None else {"graded_by": graded_by}
    return AnswerKeyScore(
        id=f"{trace_id}-score",
        name="human-hook-grabs-attention",
        value=grade,
        source=source,
        timestamp=datetime(2026, 12, 2, tzinfo=UTC),
        comment=comment,
        metadata=metadata,
        subject=ScoreSubject(kind="trace", id=trace_id),
    )


def make_source(trace_id: str, output: object, topic: str | None = None) -> GradedScriptSource:
    return GradedScriptSource(
        trace_id=trace_id,
        source_run="stress-test - 2026-12-02T09:00:00Z",
        topic=f"topic of {trace_id}" if topic is None else topic,
        unvalidated_output=output,
    )


def test_each_judge_has_one_answer_key_score_name() -> None:
    assert find_answer_key_score_name("hook_grabs_attention") == "human-hook-grabs-attention"
    assert find_answer_key_score_name("easy_to_understand") == "human-easy-to-understand"
    assert find_answer_key_score_name("ending_pays_off_hook") == "human-ending-pays-off-hook"
    assert find_answer_key_score_name("script_grounding") == "human-script-grounding"


def test_set_names_are_numbered_per_judge() -> None:
    assert build_judge_test_set_name("hook_grabs_attention", 3) == (
        "scriptwriter/judges/hook_grabs_attention/set-3"
    )
    assert (
        read_set_number("hook_grabs_attention", "scriptwriter/judges/hook_grabs_attention/set-12")
        == 12
    )
    assert (
        read_set_number("hook_grabs_attention", "scriptwriter/judges/ending_pays_off_hook/set-4")
        is None
    )
    assert (
        read_set_number("hook_grabs_attention", "scriptwriter/judges/hook_grabs_attention/set-x")
        is None
    )


def test_the_highest_set_number_compares_numbers_not_text() -> None:
    dataset_names = [
        "scriptwriter/v2/dev",
        "scriptwriter/judges/hook_grabs_attention/set-9",
        "scriptwriter/judges/hook_grabs_attention/set-10",
        "scriptwriter/judges/ending_pays_off_hook/set-40",
    ]

    assert find_highest_set_number("hook_grabs_attention", dataset_names) == 10


def test_the_highest_set_number_is_0_when_the_judge_has_no_set() -> None:
    assert find_highest_set_number("hook_grabs_attention", ["scriptwriter/v2/dev"]) == 0


def test_an_item_holds_the_judge_input_the_grade_and_where_it_came_from() -> None:
    judge_test_set = build_judge_test_set(
        "hook_grabs_attention",
        HOOK_SET_NAME,
        [make_score("trace-1", grade="fail", comment="Condition 2 fails: 'the words'")],
        {"trace-1": make_source("trace-1", json.dumps(make_saved_script_output()))},
    )

    [item] = judge_test_set.items
    assert item.item_id == f"{HOOK_SET_NAME}-trace-1"
    assert item.expected_output == {"grade": "fail", "reason": "Condition 2 fails: 'the words'"}
    assert item.metadata == {
        "source_trace_id": "trace-1",
        "source_run": "stress-test - 2026-12-02T09:00:00Z",
        "graded_by": "gemini",
    }
    assert list(item.input) == ["judge_input"]


def test_the_hook_judge_input_is_only_frame_1() -> None:
    judge_test_set = build_judge_test_set(
        "hook_grabs_attention",
        HOOK_SET_NAME,
        [make_score("trace-1", grade="pass")],
        {"trace-1": make_source("trace-1", make_saved_script_output())},
    )

    judge_input = judge_test_set.items[0].input["judge_input"]
    assert "first voiceover" in judge_input
    assert "second" not in judge_input
    assert "Frame 2" not in judge_input
    assert "C1" not in judge_input


def test_the_easy_to_understand_judge_input_starts_with_the_topic() -> None:
    judge_test_set = build_judge_test_set(
        "easy_to_understand",
        EASY_SET_NAME,
        [make_score("trace-1", grade="pass")],
        {"trace-1": make_source("trace-1", make_saved_script_output())},
    )

    judge_input = judge_test_set.items[0].input["judge_input"]
    assert judge_input.startswith("<topic>\ntopic of trace-1\n</topic>")
    assert "third voiceover" in judge_input


def test_a_script_whose_topic_cant_be_read_is_left_out_of_an_easy_to_understand_set() -> None:
    judge_test_set = build_judge_test_set(
        "easy_to_understand",
        EASY_SET_NAME,
        [make_score("no-topic-trace", grade="fail")],
        {
            "no-topic-trace": make_source(
                "no-topic-trace", make_saved_script_output(), topic=UNREADABLE_TOPIC
            )
        },
    )

    assert judge_test_set.items == ()
    [left_out_script] = judge_test_set.left_out_scripts
    assert left_out_script.trace_id == "no-topic-trace"
    assert left_out_script.reason == "its topic can't be read, and this judge needs it"


def test_a_script_whose_topic_cant_be_read_still_goes_into_a_hook_set() -> None:
    judge_test_set = build_judge_test_set(
        "hook_grabs_attention",
        HOOK_SET_NAME,
        [make_score("no-topic-trace", grade="pass")],
        {
            "no-topic-trace": make_source(
                "no-topic-trace", make_saved_script_output(), topic=UNREADABLE_TOPIC
            )
        },
    )

    assert [item.source_trace_id for item in judge_test_set.items] == ["no-topic-trace"]


def test_a_grade_without_a_comment_has_an_empty_reason() -> None:
    judge_test_set = build_judge_test_set(
        "hook_grabs_attention",
        HOOK_SET_NAME,
        [make_score("trace-1", grade="Pass")],
        {"trace-1": make_source("trace-1", make_saved_script_output())},
    )

    assert judge_test_set.items[0].expected_output == {"grade": "pass", "reason": ""}


def test_a_grade_from_an_annotation_queue_is_the_owners() -> None:
    judge_test_set = build_judge_test_set(
        "hook_grabs_attention",
        HOOK_SET_NAME,
        [make_score("trace-1", grade="pass", graded_by=None, source="ANNOTATION")],
        {"trace-1": make_source("trace-1", make_saved_script_output())},
    )

    assert judge_test_set.items[0].metadata["graded_by"] == "owner"


def test_a_script_whose_output_cant_be_read_is_left_out_and_listed() -> None:
    judge_test_set = build_judge_test_set(
        "hook_grabs_attention",
        HOOK_SET_NAME,
        [make_score("failed-trace", grade="fail"), make_score("ok-trace", grade="pass")],
        {
            "failed-trace": make_source("failed-trace", FAILED_SCRIPT_OUTPUT),
            "ok-trace": make_source("ok-trace", make_saved_script_output()),
        },
    )

    assert [item.source_trace_id for item in judge_test_set.items] == ["ok-trace"]
    [left_out_script] = judge_test_set.left_out_scripts
    assert left_out_script.trace_id == "failed-trace"
    assert left_out_script.topic == "topic of failed-trace"
    assert "out of credits" in left_out_script.reason


def test_a_graded_trace_found_in_no_run_is_left_out_and_listed() -> None:
    judge_test_set = build_judge_test_set(
        "hook_grabs_attention", HOOK_SET_NAME, [make_score("lost-trace", grade="pass")], {}
    )

    assert judge_test_set.items == ()
    [left_out_script] = judge_test_set.left_out_scripts
    assert left_out_script.trace_id == "lost-trace"
    assert "no scriptwriter run" in left_out_script.reason


def test_a_grade_that_is_not_pass_or_fail_is_left_out_and_listed() -> None:
    judge_test_set = build_judge_test_set(
        "hook_grabs_attention",
        HOOK_SET_NAME,
        [make_score("trace-1", grade="maybe")],
        {"trace-1": make_source("trace-1", make_saved_script_output())},
    )

    assert judge_test_set.items == ()
    assert "'maybe'" in judge_test_set.left_out_scripts[0].reason


def test_counts_fails_and_grades_by_grader() -> None:
    sources = {
        trace_id: make_source(trace_id, make_saved_script_output())
        for trace_id in ("t1", "t2", "t3")
    }
    judge_test_set = build_judge_test_set(
        "hook_grabs_attention",
        HOOK_SET_NAME,
        [
            make_score("t1", grade="fail"),
            make_score("t2", grade="pass"),
            make_score("t3", grade="pass", graded_by="owner"),
        ],
        sources,
    )

    assert judge_test_set.fail_count == 1
    assert judge_test_set.describe_grades_by_grader() == (
        "gemini: 1 pass, 1 fail; owner: 1 pass, 0 fail"
    )
