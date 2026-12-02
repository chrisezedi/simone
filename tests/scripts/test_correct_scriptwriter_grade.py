"""The correct_scriptwriter_grade command, against a fake Langfuse.

The fake keeps scores the way Langfuse does: writing a score under an ID that already exists
replaces it. Switches make the write land late, never land, or land as a second score under a
new ID (the replacement didn't take). Scores are served in pages of two, so every listing must
follow the cursor. Nothing here touches the network.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest
from langfuse.api import GetScoresV3Response
from langfuse.api.core.pydantic_utilities import parse_obj_as
from pydantic import JsonValue

from scripts.correct_scriptwriter_grade import main

TRACE_ID = "71932b510a466c6f5f50bba74eb1231e"
OTHER_TRACE_ID = "3120722f9a72cd346953b3b278b5d7f9"
HOOK = "human-hook-grabs-attention"
ENDING = "human-ending-pays-off-hook"
SCORE_ID = f"{TRACE_ID}-{HOOK}"
SCORE_TIMESTAMP = "2026-12-02T10:00:00Z"
SCORE_DATETIME = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
CONFIG_ID = "config-pass-fail"
TEST_RUN = "hook-judge-set-1 - 2026-12-02T12:00:00Z"
FAKE_PAGE_SIZE = 2


# --- the fake Langfuse client -------------------------------------------------------------------


@dataclass(frozen=True)
class CreatedScore:
    name: str
    value: str
    trace_id: str
    score_id: str
    data_type: str
    comment: str | None
    config_id: str | None
    metadata: dict[str, JsonValue]
    timestamp: datetime
    environment: str | None


def make_stored_score(
    *,
    score_id: str = SCORE_ID,
    score_name: str = HOOK,
    trace_id: str = TRACE_ID,
    value: str = "pass",
    comment: str | None = None,
    metadata: dict[str, JsonValue] | None = None,
    source: str = "API",
    timestamp: str = SCORE_TIMESTAMP,
    config_id: str | None = None,
    environment: str = "default",
) -> dict[str, JsonValue]:
    """One score as Langfuse's v3 scores API returns it with fields "details,subject"."""
    stored_score: dict[str, JsonValue] = {
        "id": score_id,
        "projectId": "project",
        "name": score_name,
        "dataType": "CATEGORICAL",
        "value": value,
        "source": source,
        "timestamp": timestamp,
        "environment": environment,
        "createdAt": timestamp,
        "updatedAt": timestamp,
        "subject": {"kind": "trace", "id": trace_id},
    }
    if comment is not None:
        stored_score["comment"] = comment
    if metadata is not None:
        stored_score["metadata"] = metadata
    if config_id is not None:
        stored_score["configId"] = config_id
    return stored_score


@dataclass
class FakeScoresApi:
    """Serves stored scores filtered by name and trace ID, a page at a time."""

    stored_scores: list[dict[str, JsonValue]] = field(default_factory=list)
    read_count: int = 0
    error: Exception | None = None

    def get_many(
        self,
        *,
        limit: int | None = None,
        cursor: str | None = None,
        fields: str | None = None,
        name: str | None = None,
        trace_id: str | None = None,
    ) -> GetScoresV3Response:
        self.read_count += 1
        if self.error is not None:
            raise self.error
        matching_scores: list[dict[str, JsonValue]] = []
        for stored_score in self.stored_scores:
            subject = stored_score["subject"]
            assert isinstance(subject, dict)
            if name is not None and stored_score["name"] != name:
                continue
            if trace_id is not None and subject["id"] != trace_id:
                continue
            matching_scores.append(stored_score)
        start = int(cursor) if cursor is not None else 0
        page_scores = matching_scores[start : start + FAKE_PAGE_SIZE]
        next_start = start + FAKE_PAGE_SIZE
        next_cursor = str(next_start) if next_start < len(matching_scores) else None
        return parse_obj_as(
            GetScoresV3Response,
            {"data": page_scores, "meta": {"limit": FAKE_PAGE_SIZE, "cursor": next_cursor}},
        )


@dataclass
class FakeCorrectGradeApi:
    scores: FakeScoresApi


@dataclass
class FakeCorrectGradeLangfuse:
    api: FakeCorrectGradeApi
    created_scores: list[CreatedScore] = field(default_factory=list)
    flush_count: int = 0
    # How many waits go by before a written score can be read back (Langfuse saves it later).
    waits_before_written_score_shows: int = 0
    is_written_score_lost: bool = False
    # The replacement doesn't take: the score lands as a second one under this new ID.
    lands_under_score_id: str | None = None
    # The replacement doesn't take: the score lands as a second one under the same ID.
    lands_beside_the_old_score: bool = False
    pending_scores: list[dict[str, JsonValue]] = field(default_factory=list)

    def create_score(
        self,
        *,
        name: str,
        value: str,
        trace_id: str,
        score_id: str,
        data_type: str,
        comment: str | None,
        config_id: str | None,
        metadata: dict[str, JsonValue],
        timestamp: datetime,
        environment: str | None,
    ) -> None:
        self.created_scores.append(
            CreatedScore(
                name,
                value,
                trace_id,
                score_id,
                data_type,
                comment,
                config_id,
                metadata,
                timestamp,
                environment,
            )
        )
        if self.is_written_score_lost:
            return
        self.pending_scores.append(
            make_stored_score(
                score_id=self.lands_under_score_id or score_id,
                score_name=name,
                trace_id=trace_id,
                value=value,
                comment=comment,
                metadata=metadata,
                timestamp=timestamp.isoformat(),
                config_id=config_id,
                environment=environment or "default",
            )
        )

    def flush(self) -> None:
        self.flush_count += 1

    def let_pending_scores_show_when_due(self) -> None:
        if self.waits_before_written_score_shows > 0:
            self.waits_before_written_score_shows -= 1
            return
        for pending_score in self.pending_scores:
            if self.lands_beside_the_old_score:
                self.api.scores.stored_scores.append(pending_score)
                continue
            self.api.scores.stored_scores = [
                stored_score
                for stored_score in self.api.scores.stored_scores
                if stored_score["id"] != pending_score["id"]
            ]
            self.api.scores.stored_scores.append(pending_score)
        self.pending_scores = []


def langfuse_with_scores(*stored_scores: dict[str, JsonValue]) -> FakeCorrectGradeLangfuse:
    return FakeCorrectGradeLangfuse(
        api=FakeCorrectGradeApi(scores=FakeScoresApi(stored_scores=list(stored_scores)))
    )


def gemini_pass_score() -> dict[str, JsonValue]:
    return make_stored_score(value="pass", metadata={"graded_by": "gemini"})


# --- running the command ------------------------------------------------------------------------


@dataclass
class RecordedWaits:
    seconds: list[float] = field(default_factory=list)


def run_command(
    langfuse_client: FakeCorrectGradeLangfuse,
    *,
    judge: str = "hook_grabs_attention",
    trace_id: str = TRACE_ID,
    grade: str = "fail",
    reason: str | None = "The first frame opens on a date, not a question.",
    after_test: str | None = TEST_RUN,
    should_apply: bool = False,
    recorded_waits: RecordedWaits | None = None,
) -> int:
    argv = ["--judge", judge, "--trace", trace_id, "--grade", grade]
    if reason is not None:
        argv += ["--reason", reason]
    if after_test is not None:
        argv += ["--after-test", after_test]
    if should_apply:
        argv.append("--apply")
    waits = recorded_waits if recorded_waits is not None else RecordedWaits()

    def wait_and_let_scores_show(seconds: float) -> None:
        waits.seconds.append(seconds)
        langfuse_client.let_pending_scores_show_when_due()

    return main(argv, connect=lambda: langfuse_client, wait=wait_and_let_scores_show)


def never_connected() -> FakeCorrectGradeLangfuse:
    raise AssertionError("this must stop before connecting to anything")


def run_without_connecting(argv: list[str]) -> int:
    return main(argv, connect=never_connected, wait=lambda seconds: None)


def good_argv(*, reason: str = "It opens on a date.", after_test: str = TEST_RUN) -> list[str]:
    return [
        "--judge",
        "hook_grabs_attention",
        "--trace",
        TRACE_ID,
        "--grade",
        "fail",
        "--reason",
        reason,
        "--after-test",
        after_test,
    ]


# --- the dry run --------------------------------------------------------------------------------


def test_a_dry_run_prints_the_score_now_and_as_it_will_be_and_writes_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = langfuse_with_scores(gemini_pass_score())

    assert run_command(langfuse_client) == 0

    printed = capsys.readouterr().out
    assert SCORE_ID in printed
    assert "2026-12-02" in printed
    assert "pass" in printed
    assert "gemini" in printed
    assert "fail" in printed
    assert "The first frame opens on a date, not a question." in printed
    assert "corrected_after" in printed
    assert "Dry run: nothing was written" in printed
    assert langfuse_client.created_scores == []
    assert langfuse_client.flush_count == 0


# --- --apply ------------------------------------------------------------------------------------


def test_apply_sends_the_whole_score_again_with_the_kept_and_changed_fields(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = langfuse_with_scores(
        make_stored_score(
            value="pass",
            comment="Strong opening question.",
            metadata={"graded_by": "gemini", "batch": 2},
            config_id=CONFIG_ID,
            environment="sdk-experiment",
        )
    )

    assert run_command(langfuse_client, should_apply=True) == 0

    assert langfuse_client.created_scores == [
        CreatedScore(
            name=HOOK,
            value="fail",
            trace_id=TRACE_ID,
            score_id=SCORE_ID,
            data_type="CATEGORICAL",
            comment="The first frame opens on a date, not a question.",
            config_id=CONFIG_ID,
            metadata={
                "graded_by": "owner",
                "batch": 2,
                "first_graded_by": "gemini",
                "first_grade": "pass",
                "first_reason": "Strong opening question.",
                "corrected_after": TEST_RUN,
            },
            timestamp=SCORE_DATETIME,
            environment="sdk-experiment",
        )
    ]
    assert langfuse_client.flush_count == 1
    assert "Corrected" in capsys.readouterr().out


def test_a_score_without_a_config_id_is_sent_without_one() -> None:
    langfuse_client = langfuse_with_scores(gemini_pass_score())

    assert run_command(langfuse_client, should_apply=True) == 0

    assert langfuse_client.created_scores[0].config_id is None
    assert langfuse_client.created_scores[0].metadata["first_reason"] == ""


def test_a_pass_without_a_reason_clears_the_old_reason_with_an_empty_comment() -> None:
    langfuse_client = langfuse_with_scores(
        make_stored_score(
            value="fail", comment="Opens on a date.", metadata={"graded_by": "gemini"}
        )
    )

    assert run_command(langfuse_client, grade="pass", reason=None, should_apply=True) == 0

    created_score = langfuse_client.created_scores[0]
    assert created_score.value == "pass"
    assert created_score.comment == ""
    assert created_score.metadata["first_grade"] == "fail"
    assert created_score.metadata["first_reason"] == "Opens on a date."


def test_a_second_correction_keeps_the_first_grade_reason_and_grader() -> None:
    langfuse_client = langfuse_with_scores(
        make_stored_score(
            value="fail",
            comment="Opens on a date.",
            metadata={
                "graded_by": "owner",
                "first_graded_by": "gemini",
                "first_grade": "pass",
                "first_reason": "Strong opening question.",
                "corrected_after": "an earlier test run",
            },
        )
    )

    assert run_command(langfuse_client, grade="pass", reason="On second look it grabs.") == 0
    assert (
        run_command(
            langfuse_client, grade="pass", reason="On second look it grabs.", should_apply=True
        )
        == 0
    )

    assert langfuse_client.created_scores[0].metadata == {
        "graded_by": "owner",
        "first_graded_by": "gemini",
        "first_grade": "pass",
        "first_reason": "Strong opening question.",
        "corrected_after": TEST_RUN,
    }


def test_an_annotation_queue_score_is_corrected_and_graded_by_the_owner() -> None:
    langfuse_client = langfuse_with_scores(
        make_stored_score(value="pass", source="ANNOTATION", config_id=CONFIG_ID)
    )

    assert run_command(langfuse_client, should_apply=True) == 0

    created_score = langfuse_client.created_scores[0]
    assert created_score.metadata["graded_by"] == "owner"
    assert created_score.metadata["first_graded_by"] == "owner"
    assert created_score.config_id == CONFIG_ID


def test_when_the_trace_has_two_scores_the_latest_is_corrected_with_a_warning(
    capsys: pytest.CaptureFixture[str],
) -> None:
    older_score = make_stored_score(
        score_id="older-score", value="fail", timestamp="2026-12-01T09:00:00Z"
    )
    latest_score = make_stored_score(score_id=SCORE_ID, value="pass")
    langfuse_client = langfuse_with_scores(older_score, latest_score)

    assert run_command(langfuse_client, should_apply=True) == 0

    printed = capsys.readouterr().out
    assert "Warning" in printed
    assert [created.score_id for created in langfuse_client.created_scores] == [SCORE_ID]


def test_apply_waits_until_the_new_grade_can_be_read_back() -> None:
    langfuse_client = langfuse_with_scores(gemini_pass_score())
    langfuse_client.waits_before_written_score_shows = 2
    recorded_waits = RecordedWaits()

    assert run_command(langfuse_client, should_apply=True, recorded_waits=recorded_waits) == 0

    assert recorded_waits.seconds == [5.0, 5.0, 5.0]


# --- the read back fails ------------------------------------------------------------------------


def test_a_second_score_after_writing_exits_3_and_names_every_score_and_the_one_to_delete(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = langfuse_with_scores(gemini_pass_score())
    langfuse_client.lands_under_score_id = "new-score-id"

    assert run_command(langfuse_client, should_apply=True) == 3

    printed = capsys.readouterr().out
    assert SCORE_ID in printed
    assert "new-score-id" in printed
    assert "didn't take" in printed
    assert "delete" in printed


def test_a_second_score_under_the_same_id_exits_3_and_says_the_replacement_didnt_take(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = langfuse_with_scores(gemini_pass_score())
    langfuse_client.lands_beside_the_old_score = True

    assert run_command(langfuse_client, should_apply=True) == 3

    printed = capsys.readouterr().out
    assert "didn't take" in printed
    assert SCORE_ID in printed


def test_a_new_grade_that_never_shows_exits_3_and_says_check_langfuse(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = langfuse_with_scores(gemini_pass_score())
    langfuse_client.is_written_score_lost = True
    recorded_waits = RecordedWaits()

    assert run_command(langfuse_client, should_apply=True, recorded_waits=recorded_waits) == 3

    assert len(recorded_waits.seconds) == 6
    assert "check Langfuse" in capsys.readouterr().out


def test_a_langfuse_error_while_reading_back_exits_3_without_printing_its_text(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = langfuse_with_scores(gemini_pass_score())
    langfuse_client.waits_before_written_score_shows = 1

    def wait_then_break_reading(seconds: float) -> None:
        langfuse_client.api.scores.error = RuntimeError("secret response body")

    exit_code = main(
        [*good_argv(), "--apply"], connect=lambda: langfuse_client, wait=wait_then_break_reading
    )

    assert exit_code == 3
    printed = capsys.readouterr().out
    assert "secret response body" not in printed
    assert "check Langfuse" in printed


# --- refused: nothing is written ----------------------------------------------------------------


def test_a_trace_without_the_score_is_refused_with_exit_2(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = langfuse_with_scores(
        make_stored_score(score_id="elsewhere", trace_id=OTHER_TRACE_ID),
        make_stored_score(score_id="other-rubric", score_name=ENDING),
    )

    assert run_command(langfuse_client, should_apply=True) == 2

    assert "no human-hook-grabs-attention score" in capsys.readouterr().out
    assert langfuse_client.created_scores == []


def test_the_same_grade_and_reason_is_refused_with_exit_2(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = langfuse_with_scores(
        make_stored_score(
            value="fail", comment="Opens on a date.", metadata={"graded_by": "gemini"}
        )
    )

    assert run_command(langfuse_client, reason="Opens on a date.", should_apply=True) == 2

    assert "already" in capsys.readouterr().out
    assert langfuse_client.created_scores == []


def test_a_bare_pass_to_a_bare_pass_is_refused_with_exit_2() -> None:
    langfuse_client = langfuse_with_scores(gemini_pass_score())

    assert run_command(langfuse_client, grade="pass", reason=None, should_apply=True) == 2

    assert langfuse_client.created_scores == []


def test_a_score_whose_timestamp_cant_be_read_is_refused_with_exit_2(
    capsys: pytest.CaptureFixture[str],
) -> None:
    unreadable_score = gemini_pass_score()
    unreadable_score["timestamp"] = "not a time"
    langfuse_client = langfuse_with_scores(unreadable_score)

    assert run_command(langfuse_client, should_apply=True) == 2

    assert "ID or timestamp" in capsys.readouterr().out
    assert langfuse_client.created_scores == []


def test_a_score_with_a_blank_id_is_refused_with_exit_2(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = langfuse_with_scores(make_stored_score(score_id=" "))

    assert run_command(langfuse_client, should_apply=True) == 2

    assert "ID or timestamp" in capsys.readouterr().out
    assert langfuse_client.created_scores == []


def test_a_langfuse_error_while_reading_the_score_exits_2_without_printing_its_text(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = langfuse_with_scores(gemini_pass_score())
    langfuse_client.api.scores.error = RuntimeError("secret response body")

    assert run_command(langfuse_client, should_apply=True) == 2

    printed = capsys.readouterr().out
    assert "secret response body" not in printed
    assert "RuntimeError" in printed
    assert langfuse_client.created_scores == []


def test_missing_settings_exit_2(capsys: pytest.CaptureFixture[str]) -> None:
    from simone.config import ConfigError

    def missing_settings() -> FakeCorrectGradeLangfuse:
        raise ConfigError("missing required environment variable LANGFUSE_SECRET_KEY")

    assert main(good_argv(), connect=missing_settings, wait=lambda seconds: None) == 2

    assert "LANGFUSE_SECRET_KEY" in capsys.readouterr().out


# --- bad arguments: exit 1 before connecting ----------------------------------------------------


def test_a_fail_without_a_reason_exits_1_without_connecting(
    capsys: pytest.CaptureFixture[str],
) -> None:
    argv = good_argv()
    reason_position = argv.index("--reason")
    del argv[reason_position : reason_position + 2]

    assert run_without_connecting(argv) == 1

    assert "a fail needs a reason" in capsys.readouterr().out


def test_a_fail_with_a_blank_reason_exits_1_without_connecting() -> None:
    assert run_without_connecting(good_argv(reason="   ")) == 1


def test_an_unknown_judge_exits_1_without_connecting() -> None:
    argv = good_argv()
    argv[argv.index("hook_grabs_attention")] = "funny"

    assert run_without_connecting(argv) == 1


def test_a_grade_that_is_not_pass_or_fail_exits_1_without_connecting() -> None:
    argv = good_argv()
    argv[argv.index("fail")] = "maybe"

    assert run_without_connecting(argv) == 1


def test_a_missing_after_test_exits_1_without_connecting() -> None:
    argv = good_argv()
    after_test_position = argv.index("--after-test")
    del argv[after_test_position : after_test_position + 2]

    assert run_without_connecting(argv) == 1


def test_a_blank_after_test_exits_1_without_connecting() -> None:
    assert run_without_connecting(good_argv(after_test="  ")) == 1


def test_help_exits_0() -> None:
    assert run_without_connecting(["--help"]) == 0
