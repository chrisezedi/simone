"""Arranging one run's reviewed briefs for the review page: frame times, fact links, marks, totals.

Pure functions, so these tests build ``ReviewedBrief`` values by hand. The brief is the real
airplane mode brief from ``fixtures/airplane_mode_brief.json``: C9 is its hook candidate, and
C1 and C6 are disputed.
"""

import re
from collections.abc import Sequence

import pytest

from agents.research.pipeline.schemas import GatedBrief
from agents.scriptwriter import review_page_layout
from agents.scriptwriter.brief_to_model_input import validate_brief
from agents.scriptwriter.code_checks import CODE_CHECK_NAMES, CheckResult
from agents.scriptwriter.review_page_data import ReviewedBrief, SavedScript
from agents.scriptwriter.review_page_layout import (
    CodeCheckOutcome,
    FactMarks,
    FactTag,
    ReviewedBriefLayout,
    add_up_run_totals,
    brief_section_anchor,
    fact_anchor,
    frame_anchor,
    lay_out_reviewed_brief,
    lay_out_reviewed_briefs,
    time_frames_and_tag_facts,
)
from agents.scriptwriter.script_form import ScriptForm, ScriptFrame
from agents.scriptwriter.storyboard_markdown import build_storyboard_markdown
from tests.scriptwriter.test_brief_to_model_input import airplane_mode_brief
from tests.scriptwriter.test_script_form import make_script_form

AIRPLANE_MODE_TOPIC = "What happens to your phone when you turn on airplane mode?"


def make_frame(duration_seconds: float, fact_ids: list[str]) -> ScriptFrame:
    return ScriptFrame(
        title="A frame",
        duration_seconds=duration_seconds,
        scene="A phone on a tray table.",
        voiceover="What does airplane mode really do?",
        on_screen_text="Airplane mode?",
        facts=fact_ids,
    )


def make_script(frames: list[ScriptFrame]) -> ScriptForm:
    return make_script_form(
        message="Airplane mode turns off radios.", arc="Hook → End", frames=frames
    )


def save_and_read_back(script: ScriptForm) -> SavedScript:
    """The script as the review page reads it back from Langfuse, after it was saved as JSON."""
    return SavedScript.model_validate_json(script.model_dump_json())


def airplane_mode_gated_brief() -> GatedBrief:
    return validate_brief(airplane_mode_brief())


def make_reviewed_brief(
    *,
    script: ScriptForm | None,
    brief: GatedBrief | None = None,
    cost_usd: float | None = 0.02,
    fact_ids_unsure_by_judges: list[str] | None = None,
    fact_ids_graded_false_by_owner: list[str] | None = None,
    fact_ids_removed_by_judges: list[str] | None = None,
) -> ReviewedBrief:
    error_detail = None
    storyboard_markdown = None
    if script is None:
        error_detail = "openrouter:write_script: credits (402)"
    else:
        storyboard_markdown = build_storyboard_markdown(script)
    saved_script = None if script is None else save_and_read_back(script)
    return ReviewedBrief(
        topic=AIRPLANE_MODE_TOPIC,
        brief=brief or airplane_mode_gated_brief(),
        script=saved_script,
        storyboard_markdown=storyboard_markdown,
        error_detail=error_detail,
        trace_id="trace-1",
        cost_usd=cost_usd,
        fact_ids_unsure_by_judges=fact_ids_unsure_by_judges or [],
        fact_ids_graded_false_by_owner=fact_ids_graded_false_by_owner or [],
        fact_ids_removed_by_judges=fact_ids_removed_by_judges or [],
        fact_ids_removed_by_owner=[],
    )


def read_storyboard_total_duration(storyboard_markdown: str) -> str:
    duration_line = re.search(r"^duration: (.*)s$", storyboard_markdown, re.MULTILINE)
    assert duration_line is not None
    return duration_line.group(1)


# --- frame times --------------------------------------------------------------------------------


def test_the_first_frame_starts_at_zero_and_each_frame_starts_where_the_last_one_ended() -> None:
    script = make_script([make_frame(3, []), make_frame(2.5, []), make_frame(4, [])])

    timed_script = time_frames_and_tag_facts(script.frames, set())

    start_and_end_times: list[tuple[str, str]] = []
    for timed_frame in timed_script.timed_frames:
        start_and_end_times.append((timed_frame.start_seconds_text, timed_frame.end_seconds_text))
    assert start_and_end_times == [("0", "3"), ("3", "5.5"), ("5.5", "9.5")]
    assert timed_script.total_duration_text == "9.5"
    assert timed_script.frame_count == 3


def test_frames_are_numbered_from_one() -> None:
    timed_script = time_frames_and_tag_facts([make_frame(3, []), make_frame(2, [])], set())

    frame_numbers: list[int] = []
    for timed_frame in timed_script.timed_frames:
        frame_numbers.append(timed_frame.frame_number)
    assert frame_numbers == [1, 2]


def test_the_last_frame_ends_at_the_storyboard_total_even_with_awkward_durations() -> None:
    script = make_script(
        [make_frame(2.95, []), make_frame(0.04, []), make_frame(0.25, []), make_frame(0.1, [])]
    )

    timed_script = time_frames_and_tag_facts(script.frames, set())

    storyboard_total = read_storyboard_total_duration(build_storyboard_markdown(script))
    assert timed_script.timed_frames[-1].end_seconds_text == storyboard_total
    assert timed_script.total_duration_text == storyboard_total
    # 3 + 0.1 (never shorter than 0.1 s) + 0.3 (halves round up) + 0.1, added without float drift.
    assert storyboard_total == "3.5"


# --- links between frames and facts -------------------------------------------------------------


def test_each_fact_lists_the_frames_that_use_it_once_each() -> None:
    script = make_script(
        [make_frame(3, ["C9"]), make_frame(3, ["C1", "C1", "C9"]), make_frame(3, ["C6"])]
    )

    layout = lay_out_reviewed_brief(1, make_reviewed_brief(script=script))

    frames_by_fact_id: dict[str, tuple[int, ...]] = {}
    for fact_with_links in layout.facts_with_links:
        frames_by_fact_id[fact_with_links.fact.id] = fact_with_links.frame_numbers_using_fact
    assert frames_by_fact_id["C9"] == (1, 2)
    assert frames_by_fact_id["C1"] == (2,)
    assert frames_by_fact_id["C6"] == (3,)


def test_a_fact_no_frame_uses_is_listed_as_unused() -> None:
    script = make_script([make_frame(3, ["C9"])])

    layout = lay_out_reviewed_brief(1, make_reviewed_brief(script=script))

    assert "C19" in layout.unused_fact_ids
    assert "C9" not in layout.unused_fact_ids
    for fact_with_links in layout.facts_with_links:
        if fact_with_links.fact.id == "C19":
            assert not fact_with_links.is_used_in_script


def test_a_tag_that_matches_no_fact_in_the_brief_fails_the_fact_tags_check() -> None:
    script = make_script([make_frame(3, ["C9", "C99"])])

    layout = lay_out_reviewed_brief(1, make_reviewed_brief(script=script))

    fact_tags_outcome = find_code_check_outcome(layout, "fact_tags_exist_in_brief")
    assert fact_tags_outcome.result is not None
    assert not fact_tags_outcome.result.passed
    assert fact_tags_outcome.result.reason == "Frame 1 tags C99, which isn't in the brief"
    assert layout.timed_script is not None
    assert layout.timed_script.timed_frames[0].fact_tags == (
        FactTag(fact_id="C9", is_fact_in_brief=True),
        FactTag(fact_id="C99", is_fact_in_brief=False),
    )


def test_fact_tags_are_cleaned_the_way_the_storyboard_writes_them() -> None:
    script = make_script([make_frame(3, [" C9\n", "", "C9"])])

    layout = lay_out_reviewed_brief(1, make_reviewed_brief(script=script))

    assert layout.timed_script is not None
    assert layout.timed_script.timed_frames[0].fact_tags == (
        FactTag(fact_id="C9", is_fact_in_brief=True),
    )


def test_a_failed_brief_has_no_timed_script_and_no_unused_facts() -> None:
    layout = lay_out_reviewed_brief(1, make_reviewed_brief(script=None))

    assert not layout.has_script
    assert layout.timed_script is None
    assert layout.unused_fact_ids == ()
    assert len(layout.facts_with_links) == 13


def test_an_unreadable_brief_has_no_facts_and_every_tag_is_unknown() -> None:
    reviewed_brief = make_reviewed_brief(script=make_script([make_frame(3, ["C9"])]))
    unreadable_brief = ReviewedBrief(
        topic=reviewed_brief.topic,
        brief=None,
        script=reviewed_brief.script,
        storyboard_markdown=reviewed_brief.storyboard_markdown,
        error_detail="not a valid brief",
        trace_id=None,
        cost_usd=None,
        fact_ids_unsure_by_judges=[],
        fact_ids_graded_false_by_owner=[],
        fact_ids_removed_by_judges=[],
        fact_ids_removed_by_owner=[],
    )

    layout = lay_out_reviewed_brief(1, unreadable_brief)

    assert layout.facts_with_links == ()
    # With no brief there are no fact IDs to compare against, so the fact tags check can't run
    # (a fail would wrongly blame the script); the other three still run.
    fact_tags_outcome = find_code_check_outcome(layout, "fact_tags_exist_in_brief")
    assert fact_tags_outcome.result is None
    assert fact_tags_outcome.could_not_run_reason == "the brief couldn't be read"
    for check_name in CODE_CHECK_NAMES[1:]:
        assert find_code_check_outcome(layout, check_name).result is not None


# --- code checks ----------------------------------------------------------------------------------


def find_code_check_outcome(layout: ReviewedBriefLayout, check_name: str) -> CodeCheckOutcome:
    [outcome] = [
        outcome for outcome in layout.code_check_outcomes if outcome.check_name == check_name
    ]
    return outcome


def test_a_written_script_gets_the_four_code_checks_in_order() -> None:
    script = make_script([make_frame(3, ["C9"])])

    layout = lay_out_reviewed_brief(1, make_reviewed_brief(script=script))

    assert tuple(outcome.check_name for outcome in layout.code_check_outcomes) == CODE_CHECK_NAMES
    # A 3-second script is far too short; the rest pass.
    length_outcome = find_code_check_outcome(layout, "length_within_60_to_120_seconds")
    assert length_outcome.result is not None
    assert length_outcome.result.reason == "Total length 3 s"
    assert find_code_check_outcome(layout, "fact_tags_exist_in_brief").result == CheckResult(
        check_name="fact_tags_exist_in_brief",
        passed=True,
        reason=None,
        limit="every fact tag is a fact in the brief",
    )


def test_a_failed_brief_gets_no_code_checks() -> None:
    layout = lay_out_reviewed_brief(1, make_reviewed_brief(script=None))

    assert layout.code_check_outcomes == ()


def test_a_check_that_crashes_says_it_could_not_run_and_the_others_still_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def crashing_check(frames: Sequence[ScriptFrame]) -> CheckResult:
        raise ValueError("something broke")

    monkeypatch.setattr(review_page_layout, "check_voiceover_fits_frame_duration", crashing_check)
    script = make_script([make_frame(3, ["C9"])])

    layout = lay_out_reviewed_brief(1, make_reviewed_brief(script=script))

    voiceover_outcome = find_code_check_outcome(layout, "voiceover_fits_frame_duration")
    assert voiceover_outcome.result is None
    assert voiceover_outcome.could_not_run_reason == "ValueError: something broke"
    assert find_code_check_outcome(layout, "on_screen_text_is_short").result is not None


# --- marks --------------------------------------------------------------------------------------


def test_each_fact_is_marked_hook_disputed_unsure_and_owner_false_as_the_brief_says() -> None:
    reviewed_brief = make_reviewed_brief(
        script=make_script([make_frame(3, [])]),
        fact_ids_unsure_by_judges=["C8"],
        fact_ids_graded_false_by_owner=["C16", "C18"],
    )

    layout = lay_out_reviewed_brief(1, reviewed_brief)

    marks_by_fact_id: dict[str, FactMarks] = {}
    for fact_with_links in layout.facts_with_links:
        marks_by_fact_id[fact_with_links.fact.id] = fact_with_links.marks
    no_marks = FactMarks(
        is_hook_candidate=False,
        is_disputed=False,
        is_unsure_by_judges=False,
        is_graded_false_by_owner=False,
    )
    assert marks_by_fact_id["C9"] == FactMarks(
        is_hook_candidate=True,
        is_disputed=False,
        is_unsure_by_judges=False,
        is_graded_false_by_owner=False,
    )
    assert marks_by_fact_id["C1"].is_disputed
    assert marks_by_fact_id["C6"].is_disputed
    assert marks_by_fact_id["C8"].is_unsure_by_judges
    assert marks_by_fact_id["C16"].is_graded_false_by_owner
    assert marks_by_fact_id["C18"].is_graded_false_by_owner
    assert marks_by_fact_id["C19"] == no_marks


def test_the_facts_removed_by_the_judges_are_listed_by_id() -> None:
    reviewed_brief = make_reviewed_brief(script=None, fact_ids_removed_by_judges=["C9", "C45"])

    layout = lay_out_reviewed_brief(1, reviewed_brief)

    assert layout.fact_ids_removed_by_judges == ("C9", "C45")


def test_facts_keep_the_order_of_the_brief() -> None:
    layout = lay_out_reviewed_brief(1, make_reviewed_brief(script=None))

    fact_ids: list[str] = []
    for fact_with_links in layout.facts_with_links:
        fact_ids.append(fact_with_links.fact.id)
    assert fact_ids[:3] == ["C9", "C19", "C1"]


# --- numbering and anchors ----------------------------------------------------------------------


def test_reviewed_briefs_are_numbered_from_one_in_the_order_given() -> None:
    layouts = lay_out_reviewed_briefs(
        [make_reviewed_brief(script=None), make_reviewed_brief(script=None)]
    )

    assert [layouts[0].brief_number, layouts[1].brief_number] == [1, 2]


def test_anchors_name_the_brief_the_fact_and_the_frame() -> None:
    assert brief_section_anchor(3) == "brief-3"
    assert fact_anchor(3, "C9") == "brief-3-C9"
    assert frame_anchor(3, 2) == "brief-3-frame-2"


# --- totals -------------------------------------------------------------------------------------


def test_the_totals_count_ok_and_failed_briefs_and_add_up_the_known_costs() -> None:
    script = make_script([make_frame(3, [])])
    reviewed_briefs = [
        make_reviewed_brief(script=script, cost_usd=0.25),
        make_reviewed_brief(script=script, cost_usd=0.5),
        make_reviewed_brief(script=script, cost_usd=None),
        make_reviewed_brief(script=None, cost_usd=None),
    ]

    run_totals = add_up_run_totals(reviewed_briefs)

    assert run_totals.brief_count == 4
    assert run_totals.briefs_with_script_count == 3
    assert run_totals.briefs_without_script_count == 1
    assert run_totals.total_known_cost_usd == 0.75
    assert run_totals.briefs_with_unknown_cost_count == 2


def test_the_totals_of_an_empty_run_are_all_zero() -> None:
    run_totals = add_up_run_totals([])

    assert run_totals.brief_count == 0
    assert run_totals.briefs_with_script_count == 0
    assert run_totals.briefs_without_script_count == 0
    assert run_totals.total_known_cost_usd == 0
    assert run_totals.briefs_with_unknown_cost_count == 0
