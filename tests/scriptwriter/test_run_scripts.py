"""Reading a scriptwriter run's scripts, numbered as on the review page, against a fake Langfuse.

The fake client and the three real experiment item fixtures come from
``tests/scriptwriter/test_review_page_data.py``. The dataset lists the marathon brief (whose
script failed), then WeatherNext, then El Niño; Langfuse lists the experiment items in another
order, so the numbers must come from the dataset's order, as on the review page.
"""

from dataclasses import replace

import pytest
from langfuse.api import Experiment, ExperimentItem

from agents.scriptwriter.review_page_data import (
    ScriptwriterRunNotFoundError,
    find_scriptwriter_run,
    read_reviewed_brief,
    read_reviewed_briefs,
)
from agents.scriptwriter.review_page_layout import lay_out_reviewed_briefs
from agents.scriptwriter.run_scripts import number_reviewed_briefs, read_run_scripts
from tests.scriptwriter.test_review_page_data import (
    FakeLangfuseClient,
    change_experiment_item,
    el_nino_experiment_item,
    make_experiment,
    make_langfuse_client,
    marathon_failed_experiment_item,
    weathernext_experiment_item,
)

RUN_NAME = "scriptwriter-v3-on-stress-test-round-1 - 2026-12-02T10:00:00.000000Z"
RUN_LABEL = "scriptwriter-v3-on-stress-test-round-1"
WEATHERNEXT_TRACE_ID = "71932b510a466c6f5f50bba74eb1231e"
EL_NINO_TRACE_ID = "3120722f9a72cd346953b3b278b5d7f9"
MARATHON_TRACE_ID = "c4dd2243a6f3e8ebf10e95d80c2d509b"


def moved_into_run(experiment_item: ExperimentItem, experiment: Experiment) -> ExperimentItem:
    return change_experiment_item(experiment_item, {"experiment_id": experiment.id})


def langfuse_with_three_script_run() -> FakeLangfuseClient:
    """The run's experiment items, listed by Langfuse in an order unlike the dataset's."""
    experiment = make_experiment(RUN_NAME, "2026-12-02T10:00:00Z")
    return make_langfuse_client(
        experiments=[experiment],
        experiment_items=[
            moved_into_run(el_nino_experiment_item(), experiment),
            moved_into_run(weathernext_experiment_item(), experiment),
            moved_into_run(marathon_failed_experiment_item(), experiment),
        ],
    )


def test_scripts_are_numbered_from_1_in_the_review_pages_order() -> None:
    langfuse_client = langfuse_with_three_script_run()

    run_scripts = read_run_scripts(langfuse_client, RUN_LABEL)

    numbers_and_trace_ids = [(script.number, script.trace_id) for script in run_scripts.scripts]
    assert numbers_and_trace_ids == [
        (1, MARATHON_TRACE_ID),
        (2, WEATHERNEXT_TRACE_ID),
        (3, EL_NINO_TRACE_ID),
    ]


def test_the_numbers_match_the_review_pages_brief_numbers() -> None:
    langfuse_client = langfuse_with_three_script_run()
    run = find_scriptwriter_run(langfuse_client, RUN_LABEL)
    page_layouts = lay_out_reviewed_briefs(read_reviewed_briefs(langfuse_client, run))

    run_scripts = read_run_scripts(langfuse_client, RUN_LABEL)

    page_numbers_and_topics = [
        (layout.brief_number, layout.reviewed_brief.topic) for layout in page_layouts
    ]
    script_numbers_and_topics = [(script.number, script.topic) for script in run_scripts.scripts]
    assert script_numbers_and_topics == page_numbers_and_topics


def test_the_run_found_is_given_back_with_its_full_name() -> None:
    run_scripts = read_run_scripts(langfuse_with_three_script_run(), RUN_LABEL)

    assert run_scripts.run.details.run_name == RUN_NAME


def test_a_written_script_has_its_saved_script_and_no_problem() -> None:
    run_scripts = read_run_scripts(langfuse_with_three_script_run(), RUN_LABEL)

    weathernext_script = run_scripts.scripts[1]
    assert weathernext_script.topic.startswith("What does Google's new WeatherNext 3")
    assert weathernext_script.saved_script is not None
    assert weathernext_script.problem is None
    assert weathernext_script.can_be_graded


def test_a_failed_script_has_its_problem_and_no_saved_script() -> None:
    run_scripts = read_run_scripts(langfuse_with_three_script_run(), RUN_LABEL)

    marathon_script = run_scripts.scripts[0]
    assert marathon_script.saved_script is None
    assert marathon_script.problem == "openrouter:write_script: credits (402)"
    assert not marathon_script.can_be_graded


def test_a_script_without_a_trace_id_cant_be_graded_and_says_why() -> None:
    # The SDK always gives a trace ID, but ReviewedBrief allows None, so this is handled.
    written_brief = replace(read_reviewed_brief(weathernext_experiment_item()), trace_id=None)

    [numbered_script] = number_reviewed_briefs([written_brief])

    assert numbered_script.saved_script is not None
    assert numbered_script.problem == "no trace ID was saved"
    assert not numbered_script.can_be_graded


def test_a_run_that_doesnt_exist_raises_the_review_pages_error() -> None:
    with pytest.raises(ScriptwriterRunNotFoundError):
        read_run_scripts(langfuse_with_three_script_run(), "no-such-run")
