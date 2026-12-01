"""Arrange one run's reviewed briefs for the review page: frame times, fact links, marks, totals.

Where it sits in the flow: brief → model input → script → storyboard markdown → Langfuse →
**review page** (``review_page_data`` reads the run; this module arranges it; the HTML module
only has to write out what is arranged here).

Everything here is a pure function that returns frozen dataclasses:
- ``lay_out_reviewed_briefs`` gives one ``ReviewedBriefLayout`` per brief, numbered from 1:
  the script's frames with their start and end times and fact tags, the brief's facts with
  their marks and the frames that use them, and the brief's caveats with their fact tags.
- ``add_up_run_totals`` gives the counts and the cost for the top of the page.
- ``brief_section_anchor``, ``fact_anchor`` and ``frame_anchor`` name the page's link targets.

Frame times use ``round_frame_duration`` and ``decimal_seconds_to_text`` from
``storyboard_markdown``, so a time on the page and a duration in the storyboard markdown can
never disagree. Fact tags are cleaned the same way the storyboard markdown cleans them.

A frame *uses* a fact when it tags the fact's ID; the page says "Used in: Frame 2" or "Not used".
"""

import math
from dataclasses import dataclass
from decimal import Decimal

from scriptwriter.review_page_data import ReviewedBrief
from scriptwriter.script_form import ScriptFrame
from scriptwriter.storyboard_markdown import (
    WIDE_ENOUGH_FOR_ANY_FLOAT,
    decimal_seconds_to_text,
    is_empty,
    put_on_one_line,
    round_frame_duration,
)
from simone.pipeline.schemas import Cited, Claim, GatedBrief

# --- what the page is built from ------------------------------------------------------------------


@dataclass(frozen=True)
class FactTag:
    """One fact ID that a frame (or a caveat) tags. Only a tag whose fact is in the brief gets a
    link."""

    fact_id: str
    is_fact_in_brief: bool


@dataclass(frozen=True)
class TimedFrame:
    """One frame of the script, with when it starts and ends: "0" and "3" for its first 3 s."""

    frame_number: int  # from 1, as in the storyboard markdown's "## Frame 1"
    frame: ScriptFrame
    start_seconds_text: str
    end_seconds_text: str
    fact_tags: tuple[FactTag, ...]


@dataclass(frozen=True)
class TimedScript:
    """The script's frames in order, with their times, and its total length."""

    timed_frames: tuple[TimedFrame, ...]
    total_duration_text: str  # equals the storyboard markdown's "duration:", without the "s"

    @property
    def frame_count(self) -> int:
        return len(self.timed_frames)


@dataclass(frozen=True)
class FactMarks:
    """The marks shown beside a fact."""

    is_hook_candidate: bool  # the brief's hook_potential
    is_disputed: bool
    is_unsure_by_judges: bool
    is_graded_false_by_owner: bool


@dataclass(frozen=True)
class FactWithLinks:
    """One fact of the brief, its marks, and the frames of the script that use it."""

    fact: Claim
    marks: FactMarks
    frame_numbers_using_fact: tuple[int, ...]

    @property
    def is_used_in_script(self) -> bool:
        return len(self.frame_numbers_using_fact) > 0


@dataclass(frozen=True)
class CaveatWithFactTags:
    """One caveat of the brief, and its fact IDs as tags that link to those facts."""

    caveat: Cited
    fact_tags: tuple[FactTag, ...]


@dataclass(frozen=True)
class ReviewedBriefLayout:
    """Everything one brief's section of the page shows.

    For a failed brief ``timed_script`` is None and ``unused_fact_ids`` is empty: with no
    script, "not used" would say nothing, so the page should show "No script" instead.
    For a brief that can't be read ``facts_with_links`` is empty, so every tag is unknown.
    """

    brief_number: int  # from 1, in the order of the page
    reviewed_brief: ReviewedBrief
    timed_script: TimedScript | None
    facts_with_links: tuple[FactWithLinks, ...]
    caveats_with_fact_tags: tuple[CaveatWithFactTags, ...]
    unknown_fact_ids: tuple[str, ...]  # tags that match no fact in the brief, in script order
    unused_fact_ids: tuple[str, ...]  # facts of the brief that no frame uses
    fact_ids_removed_by_judges: tuple[str, ...]

    @property
    def has_script(self) -> bool:
        return self.timed_script is not None


@dataclass(frozen=True)
class RunTotals:
    """The counts and the cost shown at the top of the page."""

    brief_count: int
    briefs_with_script_count: int  # shown as "ok"; includes a script whose brief can't be read
    briefs_without_script_count: int  # shown as "failed"
    total_known_cost_usd: float  # the sum of the costs that are known
    briefs_with_unknown_cost_count: int


# --- anchors --------------------------------------------------------------------------------------


def brief_section_anchor(brief_number: int) -> str:
    """The link target of a brief's section: "brief-3"."""
    return f"brief-{brief_number}"


def fact_anchor(brief_number: int, fact_id: str) -> str:
    """The link target of a fact, unique across the page: "brief-3-C13"."""
    return f"brief-{brief_number}-{fact_id}"


def frame_anchor(brief_number: int, frame_number: int) -> str:
    """The link target of a frame, unique across the page: "brief-3-frame-2"."""
    return f"brief-{brief_number}-frame-{frame_number}"


# --- laying out the briefs ------------------------------------------------------------------------


def lay_out_reviewed_briefs(reviewed_briefs: list[ReviewedBrief]) -> list[ReviewedBriefLayout]:
    """One layout per reviewed brief, numbered from 1 in the order given."""
    layouts: list[ReviewedBriefLayout] = []
    for brief_number, reviewed_brief in enumerate(reviewed_briefs, start=1):
        layouts.append(lay_out_reviewed_brief(brief_number, reviewed_brief))
    return layouts


def lay_out_reviewed_brief(brief_number: int, reviewed_brief: ReviewedBrief) -> ReviewedBriefLayout:
    """Everything one brief's section shows: its timed script, linked facts and tagged caveats."""
    facts = list_facts_of_brief(reviewed_brief.brief)
    fact_ids_in_brief = set(list_fact_ids(facts))
    timed_script: TimedScript | None = None
    if reviewed_brief.script is not None:
        timed_script = time_frames_and_tag_facts(reviewed_brief.script.frames, fact_ids_in_brief)
    facts_with_links: list[FactWithLinks] = []
    for fact in facts:
        facts_with_links.append(link_fact_to_frames(fact, reviewed_brief, timed_script))
    return ReviewedBriefLayout(
        brief_number=brief_number,
        reviewed_brief=reviewed_brief,
        timed_script=timed_script,
        facts_with_links=tuple(facts_with_links),
        caveats_with_fact_tags=tag_facts_of_caveats(reviewed_brief.brief, fact_ids_in_brief),
        unknown_fact_ids=list_unknown_fact_ids(timed_script),
        unused_fact_ids=list_unused_fact_ids(facts_with_links, timed_script),
        fact_ids_removed_by_judges=tuple(reviewed_brief.fact_ids_removed_by_judges),
    )


def list_facts_of_brief(brief: GatedBrief | None) -> list[Claim]:
    """The brief's facts in the brief's order; none when the brief couldn't be read."""
    if brief is None:
        return []
    return list(brief.claims)


def list_fact_ids(facts: list[Claim]) -> list[str]:
    """The IDs of the facts, in the same order."""
    fact_ids: list[str] = []
    for fact in facts:
        fact_ids.append(fact.id)
    return fact_ids


# --- frame times and fact tags --------------------------------------------------------------------


def time_frames_and_tag_facts(
    frames: list[ScriptFrame], fact_ids_in_brief: set[str]
) -> TimedScript:
    """Give each of the script's frames its start and end time (the first starts at 0) and its
    fact tags, each tag saying whether its fact is in the brief.

    It takes the frames, not the whole script, because frames are the same in every version of
    the scriptwriter, so this works for a script being written and a script read back alike.

    Each end time adds the frame's duration as the storyboard markdown writes it (rounded,
    never under 0.1 s) to its start, as a Decimal, so the last end time is exactly the
    storyboard markdown's total ``duration:``.
    """
    timed_frames: list[TimedFrame] = []
    start_seconds = Decimal(0)
    for frame_number, frame in enumerate(frames, start=1):
        # Added in the storyboard markdown's wide decimal context, as it adds its total, so a
        # huge duration is never rounded differently here.
        end_seconds = WIDE_ENOUGH_FOR_ANY_FLOAT.add(start_seconds, round_frame_duration(frame))
        timed_frame = TimedFrame(
            frame_number=frame_number,
            frame=frame,
            start_seconds_text=decimal_seconds_to_text(start_seconds),
            end_seconds_text=decimal_seconds_to_text(end_seconds),
            fact_tags=tag_facts_of_frame(frame, fact_ids_in_brief),
        )
        timed_frames.append(timed_frame)
        start_seconds = end_seconds
    return TimedScript(
        timed_frames=tuple(timed_frames),
        total_duration_text=decimal_seconds_to_text(start_seconds),
    )


def tag_facts_of_frame(frame: ScriptFrame, fact_ids_in_brief: set[str]) -> tuple[FactTag, ...]:
    """The frame's fact IDs, cleaned as the storyboard markdown cleans them, each listed once."""
    fact_tags: list[FactTag] = []
    tagged_fact_ids: set[str] = set()
    for fact_id_as_written in frame.facts:
        fact_id = put_on_one_line(fact_id_as_written)
        if is_empty(fact_id) or fact_id in tagged_fact_ids:
            continue
        tagged_fact_ids.add(fact_id)
        fact_tags.append(FactTag(fact_id=fact_id, is_fact_in_brief=fact_id in fact_ids_in_brief))
    return tuple(fact_tags)


# --- facts: links and marks -----------------------------------------------------------------------


def link_fact_to_frames(
    fact: Claim, reviewed_brief: ReviewedBrief, timed_script: TimedScript | None
) -> FactWithLinks:
    """The fact with its marks and the numbers of the frames that use it."""
    return FactWithLinks(
        fact=fact,
        marks=mark_fact(fact, reviewed_brief),
        frame_numbers_using_fact=find_frames_using_fact(fact.id, timed_script),
    )


def mark_fact(fact: Claim, reviewed_brief: ReviewedBrief) -> FactMarks:
    """Which marks the fact gets, from the brief itself and the judges' and owner's lists."""
    return FactMarks(
        is_hook_candidate=fact.hook_potential,
        is_disputed=fact.disputed,
        is_unsure_by_judges=fact.id in reviewed_brief.fact_ids_unsure_by_judges,
        is_graded_false_by_owner=fact.id in reviewed_brief.fact_ids_graded_false_by_owner,
    )


def find_frames_using_fact(fact_id: str, timed_script: TimedScript | None) -> tuple[int, ...]:
    """The numbers of the frames that tag this fact, in order; none when there is no script."""
    if timed_script is None:
        return ()
    frame_numbers: list[int] = []
    for timed_frame in timed_script.timed_frames:
        if does_frame_use_fact(timed_frame, fact_id):
            frame_numbers.append(timed_frame.frame_number)
    return tuple(frame_numbers)


def does_frame_use_fact(timed_frame: TimedFrame, fact_id: str) -> bool:
    """Whether one of the frame's tags is this fact's ID."""
    return any(fact_tag.fact_id == fact_id for fact_tag in timed_frame.fact_tags)


def list_unknown_fact_ids(timed_script: TimedScript | None) -> tuple[str, ...]:
    """The tags that match no fact in the brief, each once, in the order the script uses them."""
    if timed_script is None:
        return ()
    unknown_fact_ids: list[str] = []
    for timed_frame in timed_script.timed_frames:
        for fact_tag in timed_frame.fact_tags:
            if not fact_tag.is_fact_in_brief and fact_tag.fact_id not in unknown_fact_ids:
                unknown_fact_ids.append(fact_tag.fact_id)
    return tuple(unknown_fact_ids)


def list_unused_fact_ids(
    facts_with_links: list[FactWithLinks], timed_script: TimedScript | None
) -> tuple[str, ...]:
    """The facts no frame uses; none for a failed brief, which has no script to use them."""
    if timed_script is None:
        return ()
    unused_fact_ids: list[str] = []
    for fact_with_links in facts_with_links:
        if not fact_with_links.is_used_in_script:
            unused_fact_ids.append(fact_with_links.fact.id)
    return tuple(unused_fact_ids)


# --- caveats --------------------------------------------------------------------------------------


def tag_facts_of_caveats(
    brief: GatedBrief | None, fact_ids_in_brief: set[str]
) -> tuple[CaveatWithFactTags, ...]:
    """Each caveat of the brief with its fact IDs as tags, as written in the brief; none when
    the brief couldn't be read."""
    if brief is None:
        return ()
    caveats_with_fact_tags: list[CaveatWithFactTags] = []
    for caveat in brief.caveats:
        fact_tags = tag_facts_of_caveat(caveat, fact_ids_in_brief)
        caveats_with_fact_tags.append(CaveatWithFactTags(caveat=caveat, fact_tags=fact_tags))
    return tuple(caveats_with_fact_tags)


def tag_facts_of_caveat(caveat: Cited, fact_ids_in_brief: set[str]) -> tuple[FactTag, ...]:
    """The caveat's fact IDs as tags, in its order, each saying whether its fact is in the brief."""
    fact_tags: list[FactTag] = []
    for fact_id in caveat.claim_ids:
        fact_tags.append(FactTag(fact_id=fact_id, is_fact_in_brief=fact_id in fact_ids_in_brief))
    return tuple(fact_tags)


# --- totals ---------------------------------------------------------------------------------------


def add_up_run_totals(reviewed_briefs: list[ReviewedBrief]) -> RunTotals:
    """The counts and the known cost of the whole run, for the top of the page."""
    briefs_with_script_count = 0
    known_costs_usd: list[float] = []
    for reviewed_brief in reviewed_briefs:
        if reviewed_brief.script is not None:
            briefs_with_script_count += 1
        if reviewed_brief.cost_usd is not None:
            known_costs_usd.append(reviewed_brief.cost_usd)
    return RunTotals(
        brief_count=len(reviewed_briefs),
        briefs_with_script_count=briefs_with_script_count,
        briefs_without_script_count=len(reviewed_briefs) - briefs_with_script_count,
        # fsum adds floats without the rounding drift of adding them one by one.
        total_known_cost_usd=math.fsum(known_costs_usd),
        briefs_with_unknown_cost_count=len(reviewed_briefs) - len(known_costs_usd),
    )
