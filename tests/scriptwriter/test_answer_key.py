"""Finding the one answer-key score to correct on a trace, against a fake Langfuse scores API."""

from dataclasses import dataclass, field

import pytest
from langfuse.api import GetScoresV3Response
from langfuse.api.core.pydantic_utilities import parse_obj_as
from pydantic import JsonValue

from agents.scriptwriter.answer_key import (
    NoAnswerKeyScoreError,
    find_latest_answer_key_score_on_trace,
)

HOOK_SCORE_NAME = "human-hook-grabs-attention"
HOOK_CONFIG_ID = "hook-config-id"


def make_score(
    trace_id: str,
    *,
    score_id: str,
    timestamp: str = "2026-12-02T10:00:00Z",
    score_name: str = HOOK_SCORE_NAME,
    config_id: str | None = HOOK_CONFIG_ID,
) -> dict[str, JsonValue]:
    """One score as Langfuse's v3 scores API returns it with fields "details,subject"."""
    return {
        "id": score_id,
        "projectId": "project",
        "name": score_name,
        "dataType": "CATEGORICAL",
        "value": "fail",
        "source": "API",
        "timestamp": timestamp,
        "environment": "default",
        "createdAt": timestamp,
        "updatedAt": timestamp,
        "comment": "Condition 2 fails",
        "configId": config_id,
        "metadata": {"graded_by": "gemini"},
        "subject": {"kind": "trace", "id": trace_id},
    }


@dataclass(frozen=True)
class ScoresRequest:
    name: str | None
    trace_id: str | None
    fields: str | None
    cursor: str | None


@dataclass
class FakeScoresApi:
    scores: list[dict[str, JsonValue]]
    page_size: int = 100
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
        self.requests.append(
            ScoresRequest(name=name, trace_id=trace_id, fields=fields, cursor=cursor)
        )
        matching_scores = [
            score
            for score in self.scores
            if score["name"] == name
            and isinstance(score["subject"], dict)
            and score["subject"]["id"] == trace_id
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


def test_the_latest_of_two_scores_is_returned_with_a_warning(
    capsys: pytest.CaptureFixture[str],
) -> None:
    scores_api = FakeScoresApi(
        [
            make_score("trace-1", score_id="older", timestamp="2026-12-01T10:00:00Z"),
            make_score("trace-1", score_id="newer", timestamp="2026-12-02T10:00:00Z"),
        ]
    )

    score = find_latest_answer_key_score_on_trace(scores_api, "hook_grabs_attention", "trace-1")

    assert score.id == "newer"
    printed = capsys.readouterr().out
    assert "Warning: trace trace-1 has 2 human-hook-grabs-attention scores" in printed
    assert "only the latest" in printed


def test_a_single_score_is_returned_without_a_warning(
    capsys: pytest.CaptureFixture[str],
) -> None:
    scores_api = FakeScoresApi([make_score("trace-1", score_id="only")])

    score = find_latest_answer_key_score_on_trace(scores_api, "hook_grabs_attention", "trace-1")

    assert score.id == "only"
    assert score.trace_id == "trace-1"
    assert capsys.readouterr().out == ""


def test_no_score_on_the_trace_raises_an_error_naming_the_score_and_trace() -> None:
    scores_api = FakeScoresApi([make_score("trace-2", score_id="elsewhere")])

    with pytest.raises(NoAnswerKeyScoreError) as raised:
        find_latest_answer_key_score_on_trace(scores_api, "hook_grabs_attention", "trace-1")

    assert HOOK_SCORE_NAME in str(raised.value)
    assert "trace-1" in str(raised.value)


def test_the_config_id_and_data_type_are_read_so_a_correction_can_send_them_back() -> None:
    scores_api = FakeScoresApi([make_score("trace-1", score_id="only")])

    score = find_latest_answer_key_score_on_trace(scores_api, "hook_grabs_attention", "trace-1")

    assert score.config_id == HOOK_CONFIG_ID
    assert score.data_type == "CATEGORICAL"


def test_a_score_without_a_config_has_no_config_id() -> None:
    scores_api = FakeScoresApi([make_score("trace-1", score_id="only", config_id=None)])

    score = find_latest_answer_key_score_on_trace(scores_api, "hook_grabs_attention", "trace-1")

    assert score.config_id is None


def test_the_judges_score_name_and_the_trace_are_asked_for_with_details() -> None:
    scores_api = FakeScoresApi([make_score("trace-1", score_id="only")])

    find_latest_answer_key_score_on_trace(scores_api, "hook_grabs_attention", "trace-1")

    assert scores_api.requests == [
        ScoresRequest(
            name=HOOK_SCORE_NAME, trace_id="trace-1", fields="details,subject", cursor=None
        )
    ]


def test_every_page_is_read() -> None:
    scores_api = FakeScoresApi(
        [
            make_score("trace-1", score_id="first", timestamp="2026-12-01T10:00:00Z"),
            make_score("trace-1", score_id="latest", timestamp="2026-12-03T10:00:00Z"),
            make_score("trace-1", score_id="middle", timestamp="2026-12-02T10:00:00Z"),
        ],
        page_size=1,
    )

    score = find_latest_answer_key_score_on_trace(scores_api, "hook_grabs_attention", "trace-1")

    assert score.id == "latest"
    assert [request.cursor for request in scores_api.requests] == [None, "1", "2"]
