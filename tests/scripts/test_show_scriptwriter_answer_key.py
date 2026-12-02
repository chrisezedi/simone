"""Tests for the command that prints the answer key's pass and fail totals, against a fake
Langfuse."""

from dataclasses import dataclass, field

import pytest
from langfuse.api import GetScoresV3Response
from langfuse.api.core.pydantic_utilities import parse_obj_as
from pydantic import JsonValue

from scripts.show_scriptwriter_answer_key import main

EASY_TO_UNDERSTAND = "human-easy-to-understand"
HOOK = "human-hook-grabs-attention"
ENDING = "human-ending-pays-off-hook"
GROUNDING = "human-script-grounding"
LEGACY_GRADED_BY = "another model, adopted by the owner as the answer key"


def make_score(
    *,
    score_name: str,
    trace_id: str,
    grade: str,
    source: str = "API",
    metadata: dict[str, JsonValue] | None = None,
    timestamp: str = "2026-12-02T10:00:00Z",
    score_id: str | None = None,
) -> dict[str, JsonValue]:
    """One score as Langfuse's v3 scores API returns it with fields "details,subject"."""
    return {
        "id": score_id or f"{trace_id}-{score_name}",
        "projectId": "project",
        "name": score_name,
        "dataType": "CATEGORICAL",
        "value": grade,
        "source": source,
        "timestamp": timestamp,
        "environment": "default",
        "createdAt": timestamp,
        "updatedAt": timestamp,
        "comment": None,
        "metadata": metadata,
        "subject": {"kind": "trace", "id": trace_id},
    }


@dataclass(frozen=True)
class ScoresRequest:
    name: str | None
    fields: str | None
    cursor: str | None


@dataclass
class FakeScoresApi:
    scores: list[dict[str, JsonValue]]
    page_size: int = 100
    error: Exception | None = None
    requests: list[ScoresRequest] = field(default_factory=list)

    def get_many(
        self,
        *,
        limit: int | None = None,
        cursor: str | None = None,
        fields: str | None = None,
        name: str | None = None,
        trace_id: str | None = None,
    ) -> GetScoresV3Response:
        self.requests.append(ScoresRequest(name=name, fields=fields, cursor=cursor))
        if self.error is not None:
            raise self.error
        # Without "details" Langfuse leaves out comment and metadata.
        include_details = fields is not None and "details" in fields.split(",")
        matching_scores = [
            score if include_details else {**score, "metadata": None}
            for score in self.scores
            if score["name"] == name
        ]
        start = int(cursor) if cursor is not None else 0
        page_scores = matching_scores[start : start + self.page_size]
        next_start = start + self.page_size
        next_cursor = str(next_start) if next_start < len(matching_scores) else None
        # Built the way the SDK reads a response, so the JSON field names (dataType, ...) work.
        return parse_obj_as(
            GetScoresV3Response,
            {"data": page_scores, "meta": {"limit": self.page_size, "cursor": next_cursor}},
        )


@dataclass
class FakeApi:
    scores: FakeScoresApi


@dataclass
class FakeLangfuse:
    api: FakeApi


def langfuse_with(scores: list[dict[str, JsonValue]], *, page_size: int = 100) -> FakeLangfuse:
    return FakeLangfuse(api=FakeApi(scores=FakeScoresApi(scores=scores, page_size=page_size)))


def run(langfuse_client: FakeLangfuse, argv: list[str] | None = None) -> int:
    return main(argv or [], connect=lambda: langfuse_client)


def rubric_row(printed: str, score_name: str) -> str:
    """The table row for one rubric."""
    for line in printed.splitlines():
        if line.startswith(score_name):
            return line
    raise AssertionError(f"no row for {score_name} in:\n{printed}")


def rubric_cells(printed: str, score_name: str) -> list[str]:
    return [cell.strip() for cell in rubric_row(printed, score_name).split("|")]


def test_counts_pass_and_fail_per_rubric(capsys: pytest.CaptureFixture[str]) -> None:
    gemini: dict[str, JsonValue] = {"graded_by": "gemini"}
    langfuse_client = langfuse_with(
        [
            make_score(score_name=ENDING, trace_id="t1", grade="pass", metadata=gemini),
            make_score(score_name=ENDING, trace_id="t2", grade="fail", metadata=gemini),
            make_score(score_name=ENDING, trace_id="t3", grade="fail", metadata=gemini),
            make_score(score_name=HOOK, trace_id="t1", grade="pass", metadata=gemini),
        ]
    )

    assert run(langfuse_client) == 0

    printed = capsys.readouterr().out
    assert rubric_cells(printed, ENDING)[1:3] == ["1", "2"]
    assert rubric_cells(printed, HOOK)[1:3] == ["1", "0"]
    assert rubric_cells(printed, GROUNDING)[1:3] == ["0", "0"]
    assert rubric_cells(printed, EASY_TO_UNDERSTAND)[1:3] == ["0", "0"]


def test_reads_each_rubric_with_details_so_metadata_comes_back() -> None:
    langfuse_client = langfuse_with([])

    run(langfuse_client)

    requests = langfuse_client.api.scores.requests
    assert {request.name for request in requests} == {
        EASY_TO_UNDERSTAND,
        HOOK,
        ENDING,
        GROUNDING,
    }
    for request in requests:
        assert request.fields is not None
        assert "details" in request.fields.split(",")


def test_splits_grades_by_grader(capsys: pytest.CaptureFixture[str]) -> None:
    langfuse_client = langfuse_with(
        [
            make_score(
                score_name=GROUNDING,
                trace_id="t1",
                grade="pass",
                metadata={"graded_by": "gemini"},
            ),
            make_score(
                score_name=GROUNDING,
                trace_id="t2",
                grade="fail",
                metadata={"graded_by": LEGACY_GRADED_BY},
            ),
            make_score(score_name=GROUNDING, trace_id="t3", grade="fail", source="ANNOTATION"),
            make_score(score_name=GROUNDING, trace_id="t4", grade="pass", source="ANNOTATION"),
            make_score(score_name=GROUNDING, trace_id="t5", grade="pass"),
        ]
    )

    assert run(langfuse_client) == 0

    by_grader = rubric_cells(capsys.readouterr().out, GROUNDING)[3]
    assert "gemini: 1 pass, 1 fail" in by_grader
    assert "owner: 1 pass, 1 fail" in by_grader
    assert "unknown: 1 pass, 0 fail" in by_grader


def test_a_trace_with_two_scores_of_one_name_is_counted_once_with_a_warning(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = langfuse_with(
        [
            make_score(
                score_name=HOOK,
                trace_id="trace-twice",
                grade="pass",
                source="ANNOTATION",
                timestamp="2026-12-01T10:00:00Z",
                score_id="older",
            ),
            make_score(
                score_name=HOOK,
                trace_id="trace-twice",
                grade="fail",
                source="ANNOTATION",
                timestamp="2026-12-02T10:00:00Z",
                score_id="newer",
            ),
        ]
    )

    assert run(langfuse_client) == 0

    printed = capsys.readouterr().out
    # The latest one counts.
    assert rubric_cells(printed, HOOK)[1:3] == ["0", "1"]
    warning_lines = [line for line in printed.splitlines() if "trace-twice" in line]
    assert len(warning_lines) == 1
    assert HOOK in warning_lines[0]


def test_says_whether_each_rubric_has_enough_fails_to_test_a_judge(
    capsys: pytest.CaptureFixture[str],
) -> None:
    ending_fails = [
        make_score(score_name=ENDING, trace_id=f"t{number}", grade="fail") for number in range(5)
    ]
    hook_fails = [
        make_score(score_name=HOOK, trace_id=f"t{number}", grade="fail") for number in range(2)
    ]
    langfuse_client = langfuse_with(ending_fails + hook_fails)

    assert run(langfuse_client) == 0

    printed = capsys.readouterr().out
    assert f"{ENDING}: enough fails to test a judge (5 of 5)" in printed
    assert f"{HOOK}: needs more fails (2 of 5)" in printed
    assert f"{GROUNDING}: needs more fails (0 of 5)" in printed


def test_reads_every_page(capsys: pytest.CaptureFixture[str]) -> None:
    ending_passes = [
        make_score(score_name=ENDING, trace_id=f"t{number}", grade="pass") for number in range(7)
    ]
    langfuse_client = langfuse_with(ending_passes, page_size=3)

    assert run(langfuse_client) == 0

    assert rubric_cells(capsys.readouterr().out, ENDING)[1:3] == ["7", "0"]
    ending_requests = [
        request for request in langfuse_client.api.scores.requests if request.name == ENDING
    ]
    assert [request.cursor for request in ending_requests] == [None, "3", "6"]


def test_a_langfuse_error_exits_2_without_printing_its_text(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = langfuse_with([])
    langfuse_client.api.scores.error = RuntimeError("secret-key sk-lf-123 in the response body")

    assert run(langfuse_client) == 2

    printed = capsys.readouterr().out
    assert "sk-lf-123" not in printed
    assert "RuntimeError" in printed


def test_help_exits_0() -> None:
    assert main(["--help"], connect=lambda: langfuse_with([])) == 0


def test_an_unknown_argument_exits_1_without_connecting() -> None:
    def connect_must_not_be_called() -> FakeLangfuse:
        raise AssertionError("connected despite a bad argument")

    assert main(["--nope"], connect=connect_must_not_be_called) == 1
