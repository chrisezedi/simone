"""The save_scriptwriter_grades command, against a fake Langfuse.

The run, its dataset and its three experiment items come from the review page's data tests
(``tests/scriptwriter/test_review_page_data.py``): script 1 is the marathon brief (its script
failed, so it can't be graded), script 2 is WeatherNext and script 3 is El Niño. Scores are
served in pages of two, so every listing must follow the cursor. Nothing here touches the
network.
"""

import json
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from langfuse.api import Experiment, ExperimentItem, GetScoresV3Response, NotFoundError
from langfuse.api.core.pydantic_utilities import parse_obj_as
from pydantic import JsonValue

from scripts.save_scriptwriter_grades import main
from tests.scriptwriter.test_review_page_data import (
    FakeDataset,
    FakeExperimentsApi,
    change_experiment_item,
    el_nino_experiment_item,
    make_experiment,
    make_langfuse_client,
    marathon_failed_experiment_item,
    weathernext_experiment_item,
)

RUN_LABEL = "scriptwriter-v3-on-stress-test-round-1"
RUN_NAME = f"{RUN_LABEL} - 2026-12-02T10:00:00.000000Z"
WEATHERNEXT_TRACE_ID = "71932b510a466c6f5f50bba74eb1231e"
EL_NINO_TRACE_ID = "3120722f9a72cd346953b3b278b5d7f9"
WEATHERNEXT_TOPIC = "What does Google's new WeatherNext 3 weather dataset release change?"
EL_NINO_TOPIC = "El nino"
MARATHON_TOPIC = "How did the 1904 Olympic marathon become one of the strangest races in history?"
ENDING = "human-ending-pays-off-hook"
GROUNDING = "human-script-grounding"
EASY = "human-easy-to-understand"
FAKE_PAGE_SIZE = 2
TIMESTAMP = "2026-12-02T10:00:00Z"


# --- the fake Langfuse client -------------------------------------------------------------------


@dataclass(frozen=True)
class CreatedScore:
    name: str
    value: str
    trace_id: str
    score_id: str
    data_type: str
    comment: str | None
    metadata: dict[str, str]


@dataclass(frozen=True)
class ScoresRequest:
    name: str | None
    trace_id: str | None
    fields: str | None
    cursor: str | None


def make_stored_score(*, score_id: str, score_name: str, trace_id: str) -> dict[str, JsonValue]:
    """One score as Langfuse's v3 scores API returns it with fields "subject"."""
    return {
        "id": score_id,
        "projectId": "project",
        "name": score_name,
        "dataType": "CATEGORICAL",
        "value": "pass",
        "source": "API",
        "timestamp": TIMESTAMP,
        "environment": "default",
        "createdAt": TIMESTAMP,
        "updatedAt": TIMESTAMP,
        "subject": {"kind": "trace", "id": trace_id},
    }


@dataclass
class FakeScoresApi:
    """Serves stored scores filtered by name and (comma-separated) trace IDs, a page at a time."""

    stored_scores: list[dict[str, JsonValue]] = field(default_factory=list)
    requests: list[ScoresRequest] = field(default_factory=list)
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
        self.requests.append(
            ScoresRequest(name=name, trace_id=trace_id, fields=fields, cursor=cursor)
        )
        if self.error is not None:
            raise self.error
        wanted_trace_ids = trace_id.split(",") if trace_id is not None else None
        include_subject = fields is not None and "subject" in fields.split(",")
        matching_scores: list[dict[str, JsonValue]] = []
        for stored_score in self.stored_scores:
            subject = stored_score["subject"]
            assert isinstance(subject, dict)
            if name is not None and stored_score["name"] != name:
                continue
            if wanted_trace_ids is not None and subject["id"] not in wanted_trace_ids:
                continue
            if include_subject:
                matching_scores.append(stored_score)
            else:
                matching_scores.append(
                    {key: value for key, value in stored_score.items() if key != "subject"}
                )
        start = int(cursor) if cursor is not None else 0
        page_scores = matching_scores[start : start + FAKE_PAGE_SIZE]
        next_start = start + FAKE_PAGE_SIZE
        next_cursor = str(next_start) if next_start < len(matching_scores) else None
        return parse_obj_as(
            GetScoresV3Response,
            {"data": page_scores, "meta": {"limit": FAKE_PAGE_SIZE, "cursor": next_cursor}},
        )


@dataclass
class FakeSaveGradesApi:
    experiments: FakeExperimentsApi
    scores: FakeScoresApi


@dataclass
class FakeSaveGradesLangfuse:
    api: FakeSaveGradesApi
    datasets_by_name: dict[str, FakeDataset]
    created_scores: list[CreatedScore] = field(default_factory=list)
    flush_count: int = 0
    # How many reads go by before a written score can be read back (Langfuse ingests later).
    reads_before_written_scores_show: int = 0
    are_written_scores_lost: bool = False
    write_error: Exception | None = None
    pending_scores: list[dict[str, JsonValue]] = field(default_factory=list)

    def get_dataset(self, name: str) -> FakeDataset:
        if name not in self.datasets_by_name:
            raise NotFoundError(body="not found")
        return self.datasets_by_name[name]

    def create_score(
        self,
        *,
        name: str,
        value: str,
        trace_id: str,
        score_id: str,
        data_type: str,
        comment: str | None,
        metadata: dict[str, str],
    ) -> None:
        if self.write_error is not None:
            raise self.write_error
        self.created_scores.append(
            CreatedScore(name, value, trace_id, score_id, data_type, comment, metadata)
        )
        if not self.are_written_scores_lost:
            self.pending_scores.append(
                make_stored_score(score_id=score_id, score_name=name, trace_id=trace_id)
            )

    def flush(self) -> None:
        self.flush_count += 1

    def let_pending_scores_show_when_due(self) -> None:
        if self.reads_before_written_scores_show > 0:
            self.reads_before_written_scores_show -= 1
            return
        self.api.scores.stored_scores += self.pending_scores
        self.pending_scores = []


def moved_into_run(experiment_item: ExperimentItem, experiment: Experiment) -> ExperimentItem:
    return change_experiment_item(experiment_item, {"experiment_id": experiment.id})


def langfuse_with_stress_run() -> FakeSaveGradesLangfuse:
    experiment = make_experiment(RUN_NAME, "2026-12-02T10:00:00Z")
    data_test_langfuse = make_langfuse_client(
        experiments=[experiment],
        experiment_items=[
            moved_into_run(el_nino_experiment_item(), experiment),
            moved_into_run(weathernext_experiment_item(), experiment),
            moved_into_run(marathon_failed_experiment_item(), experiment),
        ],
    )
    return FakeSaveGradesLangfuse(
        api=FakeSaveGradesApi(
            experiments=data_test_langfuse.api.experiments, scores=FakeScoresApi()
        ),
        datasets_by_name=data_test_langfuse.datasets_by_name,
    )


# --- running the command ------------------------------------------------------------------------


def ending_grade(
    script_number: int,
    topic: str,
    grade: str = "pass",
    *,
    reason: str = "",
    ending_starts_at: str = "So next time",
) -> dict[str, JsonValue]:
    return {
        "script": script_number,
        "topic": topic,
        "grade": grade,
        "ending_starts_at": ending_starts_at,
        "reason": reason,
    }


def two_good_ending_grades() -> list[dict[str, JsonValue]]:
    return [
        ending_grade(2, WEATHERNEXT_TOPIC, "pass"),
        ending_grade(
            3,
            EL_NINO_TOPIC,
            "fail",
            reason='Condition 1: the hook asks "why" and the ending never answers it.',
            ending_starts_at="And that is El Nino",
        ),
    ]


def write_answer_file(
    tmp_path: Path, answer: list[dict[str, JsonValue]] | dict[str, JsonValue]
) -> Path:
    answer_file = tmp_path / "answer.json"
    answer_file.write_text(json.dumps(answer))
    return answer_file


@dataclass
class RecordedWaits:
    seconds: list[float] = field(default_factory=list)


def run_command(
    langfuse_client: FakeSaveGradesLangfuse,
    answer_file: Path,
    *,
    score_name: str = ENDING,
    should_apply: bool = False,
    recorded_waits: RecordedWaits | None = None,
) -> int:
    argv = [
        "--run",
        RUN_LABEL,
        "--score",
        score_name,
        "--graded-by",
        "gemini",
        "--file",
        str(answer_file),
    ]
    if should_apply:
        argv.append("--apply")
    waits = recorded_waits if recorded_waits is not None else RecordedWaits()

    def wait_and_let_scores_show(seconds: float) -> None:
        waits.seconds.append(seconds)
        langfuse_client.let_pending_scores_show_when_due()

    return main(argv, connect=lambda: langfuse_client, wait=wait_and_let_scores_show)


def never_connected() -> FakeSaveGradesLangfuse:
    raise AssertionError("this must stop before connecting to anything")


# --- the dry run --------------------------------------------------------------------------------


def test_a_dry_run_prints_each_grade_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    langfuse_client = langfuse_with_stress_run()
    answer_file = write_answer_file(tmp_path, two_good_ending_grades())

    assert run_command(langfuse_client, answer_file) == 0

    printed = capsys.readouterr().out
    assert f"Run: {RUN_NAME}" in printed
    assert "2. pass" in printed
    assert "3. fail" in printed
    assert "Dry run: nothing was written" in printed
    assert langfuse_client.created_scores == []
    assert langfuse_client.flush_count == 0


# --- --apply ------------------------------------------------------------------------------------


def test_apply_saves_one_score_per_script_and_flushes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    langfuse_client = langfuse_with_stress_run()
    answer_file = write_answer_file(tmp_path, two_good_ending_grades())

    assert run_command(langfuse_client, answer_file, should_apply=True) == 0

    assert langfuse_client.created_scores == [
        CreatedScore(
            name=ENDING,
            value="pass",
            trace_id=WEATHERNEXT_TRACE_ID,
            score_id=f"{WEATHERNEXT_TRACE_ID}-{ENDING}",
            data_type="CATEGORICAL",
            comment='Ending starts at: "So next time"',
            metadata={"graded_by": "gemini"},
        ),
        CreatedScore(
            name=ENDING,
            value="fail",
            trace_id=EL_NINO_TRACE_ID,
            score_id=f"{EL_NINO_TRACE_ID}-{ENDING}",
            data_type="CATEGORICAL",
            comment=(
                'Condition 1: the hook asks "why" and the ending never answers it.\n'
                'Ending starts at: "And that is El Nino"'
            ),
            metadata={"graded_by": "gemini"},
        ),
    ]
    assert langfuse_client.flush_count == 1
    assert "Read back 2 of 2 scores" in capsys.readouterr().out


def test_a_score_other_than_the_ending_has_no_ending_line_and_no_comment_on_a_bare_pass(
    tmp_path: Path,
) -> None:
    langfuse_client = langfuse_with_stress_run()
    answer_file = write_answer_file(
        tmp_path,
        [
            ending_grade(2, WEATHERNEXT_TOPIC, "pass"),
            ending_grade(3, EL_NINO_TOPIC, "fail", reason='"5 degrees" is not in the brief'),
        ],
    )

    assert run_command(langfuse_client, answer_file, score_name=GROUNDING, should_apply=True) == 0

    comments = [created.comment for created in langfuse_client.created_scores]
    assert comments == [None, '"5 degrees" is not in the brief']
    assert {created.name for created in langfuse_client.created_scores} == {GROUNDING}


def test_an_easy_to_understand_answer_without_ending_starts_at_is_saved(tmp_path: Path) -> None:
    easy_answer: list[dict[str, JsonValue]] = [
        {"script": 2, "topic": WEATHERNEXT_TOPIC, "grade": "pass", "reason": ""},
        {
            "script": 3,
            "topic": EL_NINO_TOPIC,
            "grade": "fail",
            "reason": 'Uncommon words: "ENSO", "SST", "teleconnection" are not explained.',
        },
    ]
    langfuse_client = langfuse_with_stress_run()
    answer_file = write_answer_file(tmp_path, easy_answer)

    assert run_command(langfuse_client, answer_file, score_name=EASY, should_apply=True) == 0

    assert [created.value for created in langfuse_client.created_scores] == ["pass", "fail"]
    assert [created.comment for created in langfuse_client.created_scores] == [
        None,
        'Uncommon words: "ENSO", "SST", "teleconnection" are not explained.',
    ]
    assert {created.name for created in langfuse_client.created_scores} == {EASY}


def test_apply_waits_until_scores_can_be_read_back(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    langfuse_client = langfuse_with_stress_run()
    langfuse_client.reads_before_written_scores_show = 2
    answer_file = write_answer_file(tmp_path, two_good_ending_grades())
    recorded_waits = RecordedWaits()

    assert (
        run_command(langfuse_client, answer_file, should_apply=True, recorded_waits=recorded_waits)
        == 0
    )

    assert len(recorded_waits.seconds) == 3
    assert "Read back 2 of 2 scores" in capsys.readouterr().out


def test_scores_that_never_read_back_are_named_and_exit_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    langfuse_client = langfuse_with_stress_run()
    langfuse_client.are_written_scores_lost = True
    answer_file = write_answer_file(tmp_path, two_good_ending_grades())
    recorded_waits = RecordedWaits()

    assert (
        run_command(langfuse_client, answer_file, should_apply=True, recorded_waits=recorded_waits)
        == 2
    )

    printed = capsys.readouterr().out
    assert "Not found after writing" in printed
    assert "script 2" in printed
    assert "script 3" in printed
    # Bounded: about 30 seconds of waiting, then it gives up.
    assert 0 < sum(recorded_waits.seconds) <= 30


# --- refusing a script that already has the score ----------------------------------------------


def test_a_script_that_already_has_the_score_is_refused_and_nothing_is_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    langfuse_client = langfuse_with_stress_run()
    # Some unrelated scores first, so the existing one is on the second page.
    langfuse_client.api.scores.stored_scores = [
        make_stored_score(score_id="other-1", score_name=ENDING, trace_id="another-trace"),
        make_stored_score(score_id="other-2", score_name=GROUNDING, trace_id=EL_NINO_TRACE_ID),
        make_stored_score(score_id="other-3", score_name=ENDING, trace_id="yet-another-trace"),
        make_stored_score(score_id="from-the-queue", score_name=ENDING, trace_id=EL_NINO_TRACE_ID),
    ]
    answer_file = write_answer_file(tmp_path, two_good_ending_grades())

    assert run_command(langfuse_client, answer_file, should_apply=True) == 2

    printed = capsys.readouterr().out
    assert f"script 3 already has {ENDING}" in printed
    assert "script 2 already has" not in printed
    assert langfuse_client.created_scores == []
    assert langfuse_client.flush_count == 0
    for request in langfuse_client.api.scores.requests:
        assert request.name == ENDING


def test_a_dry_run_also_says_a_script_already_has_the_score(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    langfuse_client = langfuse_with_stress_run()
    langfuse_client.api.scores.stored_scores = [
        make_stored_score(score_id="old", score_name=ENDING, trace_id=WEATHERNEXT_TRACE_ID),
    ]
    answer_file = write_answer_file(tmp_path, two_good_ending_grades())

    assert run_command(langfuse_client, answer_file) == 2

    assert f"script 2 already has {ENDING}" in capsys.readouterr().out


# --- checking the pasted answer ----------------------------------------------------------------


def assert_refused_with_nothing_written(
    langfuse_client: FakeSaveGradesLangfuse, answer_file: Path
) -> None:
    assert run_command(langfuse_client, answer_file, should_apply=True) == 2
    assert langfuse_client.created_scores == []
    assert langfuse_client.flush_count == 0


def test_a_wrong_topic_is_named_and_nothing_is_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    langfuse_client = langfuse_with_stress_run()
    answer_file = write_answer_file(
        tmp_path,
        [
            ending_grade(2, EL_NINO_TOPIC),
            ending_grade(3, WEATHERNEXT_TOPIC),
        ],
    )

    assert_refused_with_nothing_written(langfuse_client, answer_file)

    printed = capsys.readouterr().out
    assert "script 2: the topic" in printed
    assert "script 3: the topic" in printed


def test_a_topic_differing_only_in_case_and_spaces_matches(tmp_path: Path) -> None:
    langfuse_client = langfuse_with_stress_run()
    answer_file = write_answer_file(
        tmp_path,
        [
            ending_grade(
                2, "  what does google's new  WeatherNext 3 weather dataset release change?"
            ),
            ending_grade(3, "EL NINO"),
        ],
    )

    assert run_command(langfuse_client, answer_file, should_apply=True) == 0


def test_a_topic_copied_with_html_escapes_matches(tmp_path: Path) -> None:
    langfuse_client = langfuse_with_stress_run()
    answer_file = write_answer_file(
        tmp_path,
        [
            ending_grade(
                2, "What does Google&#x27;s new WeatherNext 3 weather dataset release change?"
            ),
            ending_grade(3, EL_NINO_TOPIC),
        ],
    )

    assert run_command(langfuse_client, answer_file, should_apply=True) == 0


def test_a_missing_script_is_named_and_nothing_is_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    langfuse_client = langfuse_with_stress_run()
    answer_file = write_answer_file(tmp_path, [ending_grade(2, WEATHERNEXT_TOPIC)])

    assert_refused_with_nothing_written(langfuse_client, answer_file)

    assert "script 3: not graded" in capsys.readouterr().out


def test_a_duplicate_script_is_named_and_nothing_is_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    langfuse_client = langfuse_with_stress_run()
    answer_file = write_answer_file(
        tmp_path,
        [*two_good_ending_grades(), ending_grade(2, WEATHERNEXT_TOPIC, "fail", reason="x")],
    )

    assert_refused_with_nothing_written(langfuse_client, answer_file)

    assert "script 2: graded 2 times" in capsys.readouterr().out


def test_a_fail_without_a_reason_is_named_and_nothing_is_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    langfuse_client = langfuse_with_stress_run()
    answer_file = write_answer_file(
        tmp_path,
        [ending_grade(2, WEATHERNEXT_TOPIC), ending_grade(3, EL_NINO_TOPIC, "fail", reason="  ")],
    )

    assert_refused_with_nothing_written(langfuse_client, answer_file)

    assert "script 3: a fail needs a reason" in capsys.readouterr().out


def test_a_grade_that_is_not_pass_or_fail_is_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    langfuse_client = langfuse_with_stress_run()
    answer_file = write_answer_file(
        tmp_path, [ending_grade(2, WEATHERNEXT_TOPIC, "maybe"), ending_grade(3, EL_NINO_TOPIC)]
    )

    assert_refused_with_nothing_written(langfuse_client, answer_file)

    printed = capsys.readouterr().out
    assert "entry 1" in printed
    assert "grade" in printed
    # Script 2 has an entry, even if a broken one, so it isn't also reported as not graded.
    assert "script 2: not graded" not in printed


def test_a_missing_ending_start_is_named_for_the_ending_score(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    langfuse_client = langfuse_with_stress_run()
    answer_file = write_answer_file(
        tmp_path,
        [ending_grade(2, WEATHERNEXT_TOPIC, ending_starts_at=""), ending_grade(3, EL_NINO_TOPIC)],
    )

    assert_refused_with_nothing_written(langfuse_client, answer_file)

    assert "script 2: ending_starts_at is empty" in capsys.readouterr().out


def test_the_failed_script_and_an_unknown_number_are_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    langfuse_client = langfuse_with_stress_run()
    answer_file = write_answer_file(
        tmp_path,
        [
            ending_grade(1, MARATHON_TOPIC),
            *two_good_ending_grades(),
            ending_grade(9, "Something else"),
        ],
    )

    assert_refused_with_nothing_written(langfuse_client, answer_file)

    printed = capsys.readouterr().out
    assert "script 1: it failed, so it can't be graded" in printed
    assert "script 9: the run has no such script" in printed


def test_every_problem_is_named_at_once(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    langfuse_client = langfuse_with_stress_run()
    answer_file = write_answer_file(
        tmp_path,
        [ending_grade(2, "Wrong topic", "fail", reason="")],
    )

    assert_refused_with_nothing_written(langfuse_client, answer_file)

    printed = capsys.readouterr().out
    assert "script 2: the topic" in printed
    assert "script 2: a fail needs a reason" in printed
    assert "script 3: not graded" in printed


def test_invalid_json_exits_2_without_connecting(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    answer_file = tmp_path / "answer.json"
    answer_file.write_text('[{"script": 2, "topic": ')

    argv = ["--run", RUN_LABEL, "--score", ENDING, "--graded-by", "gemini", "--file"]
    assert main([*argv, str(answer_file)], connect=never_connected) == 2

    assert "isn't valid JSON" in capsys.readouterr().out


def test_json_that_is_not_a_list_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    answer_file = write_answer_file(tmp_path, {"script": 2})

    argv = ["--run", RUN_LABEL, "--score", ENDING, "--graded-by", "gemini", "--file"]
    assert main([*argv, str(answer_file)], connect=never_connected) == 2

    assert "a JSON list" in capsys.readouterr().out


def test_a_missing_file_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    argv = ["--run", RUN_LABEL, "--score", ENDING, "--graded-by", "gemini", "--file"]
    assert main([*argv, str(tmp_path / "nope.json")], connect=never_connected) == 2

    assert "Couldn't read" in capsys.readouterr().out


# --- arguments and errors ----------------------------------------------------------------------


def test_an_unknown_score_name_exits_1_without_connecting(tmp_path: Path) -> None:
    answer_file = write_answer_file(tmp_path, two_good_ending_grades())
    argv = ["--run", RUN_LABEL, "--score", "human-nope", "--graded-by", "gemini", "--file"]

    assert main([*argv, str(answer_file)], connect=never_connected) == 1


def test_help_exits_0() -> None:
    assert main(["--help"], connect=never_connected) == 0


def test_an_unknown_run_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    answer_file = write_answer_file(tmp_path, two_good_ending_grades())
    argv = ["--run", "no-such-run", "--score", ENDING, "--graded-by", "gemini", "--file"]

    assert main([*argv, str(answer_file)], connect=langfuse_with_stress_run) == 2

    assert "no-such-run" in capsys.readouterr().out


def test_a_langfuse_error_while_reading_exits_2_without_printing_its_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    langfuse_client = langfuse_with_stress_run()
    langfuse_client.api.scores.error = RuntimeError("secret-key sk-lf-123 in the response body")
    answer_file = write_answer_file(tmp_path, two_good_ending_grades())

    assert run_command(langfuse_client, answer_file, should_apply=True) == 2

    printed = capsys.readouterr().out
    assert "sk-lf-123" not in printed
    assert "RuntimeError" in printed
    assert langfuse_client.created_scores == []


def test_a_langfuse_error_while_writing_exits_2_without_printing_its_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    langfuse_client = langfuse_with_stress_run()
    langfuse_client.write_error = RuntimeError("secret-key sk-lf-123 in the response body")
    answer_file = write_answer_file(tmp_path, two_good_ending_grades())

    assert run_command(langfuse_client, answer_file, should_apply=True) == 2

    printed = capsys.readouterr().out
    assert "sk-lf-123" not in printed
    assert "RuntimeError" in printed
