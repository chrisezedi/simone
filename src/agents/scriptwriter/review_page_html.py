"""Write one scriptwriter run out as a single HTML page, each script beside the brief it came from.

Where it sits in the flow: brief → model input → script → storyboard markdown → Langfuse →
**review page** (``review_page_data`` reads the run; ``review_page_layout`` arranges it; this
module writes the HTML).

``render_review_page`` builds the whole page from small functions, one per part of the page:
the header with the run's details and totals, the list of topics, then one section per brief
with the script on the left and the brief on the right (stacked on a narrow screen). Fact tags
in the script link to their facts, and each fact links back to the frames that use it.

Above its frames, a script also shows how the model planned it, in the order the model wrote
it: its hook options, why it chose its hook, its chosen hook, its answer, its closing line, its
hard words and its whole narration. Version 2 of the scriptwriter added the hook options, the
answer and the narration; version 3 added the rest. An older script lacks some or all of them,
and the page then shows no trace of the missing ones (no empty headings).

The brief column shows only what the model was given (ADR 0019): no summary, angle or key
points. Source links are added because they help the owner check a fact.

Safety: the script is model output and the quotes are web text, so every piece of text and
every attribute value goes through ``escape``, and only http(s) URLs ever become links. The
page has no JavaScript and loads nothing from outside: its style is ``review_page.css``,
inlined, and it works offline.
"""

import html
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

from agents.research.pipeline.schemas import Quote, Source
from agents.scriptwriter.brief_to_model_input import list_source_ids_cited_by_fact
from agents.scriptwriter.code_checks import (
    FACT_TAGS_EXIST_IN_BRIEF,
    LENGTH_WITHIN_60_TO_120_SECONDS,
    ON_SCREEN_TEXT_IS_SHORT,
    VOICEOVER_FITS_FRAME_DURATION,
)
from agents.scriptwriter.review_page_data import ReviewedBrief, SavedScript, ScriptwriterRunDetails
from agents.scriptwriter.review_page_layout import (
    CaveatWithFactTags,
    CodeCheckOutcome,
    FactMarks,
    FactTag,
    FactWithLinks,
    ReviewedBriefLayout,
    RunTotals,
    TimedFrame,
    TimedScript,
    brief_section_anchor,
    fact_anchor,
    frame_anchor,
)

REVIEW_PAGE_CSS_FILE = Path(__file__).with_name("review_page.css")

# Written as named escapes so the characters can't be mistaken for a hyphen or lost in an editor.
EN_DASH = "\N{EN DASH}"
MIDDLE_DOT = "\N{MIDDLE DOT}"
VOICEOVER_ICON = "\N{STUDIO MICROPHONE}\N{VARIATION SELECTOR-16}"
ON_SCREEN_TEXT_ICON = "\N{MEMO}"

WEB_URL_SCHEMES = ("http", "https")
NOT_RECORDED = "not recorded"
# The tick box that switches to the voiceover-only view; review_page.css hides the rest of the
# page when this box is ticked, so the two must use the same id.
VOICEOVER_ONLY_SWITCH_ID = "show-voiceover-only"

# Builds the Langfuse link of one trace from its trace ID.
LangfuseTraceUrlBuilder = Callable[[str], str]


# --- small building blocks ------------------------------------------------------------------------


def escape(text: str) -> str:
    """Make text safe to put in the page, as text or as an attribute value."""
    return html.escape(text, quote=True)


def wrap_in(
    tag: str, inner_html: str, *, class_name: str | None = None, element_id: str | None = None
) -> str:
    """One element around HTML that is already safe. Only the attributes are escaped here."""
    attributes = ""
    if element_id is not None:
        attributes += f' id="{escape(element_id)}"'
    attributes += render_class_attribute(class_name)
    return f"<{tag}{attributes}>{inner_html}</{tag}>"


def render_class_attribute(class_name: str | None) -> str:
    """` class="…"` with a leading space, or nothing when there is no class."""
    if class_name is None:
        return ""
    return f' class="{escape(class_name)}"'


def render_link_within_page(anchor: str, text: str, *, class_name: str | None = None) -> str:
    """A link to another place on this page, such as a fact or a frame."""
    class_attribute = render_class_attribute(class_name)
    return f'<a href="#{escape(anchor)}"{class_attribute}>{escape(text)}</a>'


def is_web_url(url: str) -> bool:
    """Whether the URL is http(s), the only kind that may become a link (as on the board)."""
    try:
        scheme = urlsplit(url.strip()).scheme
    except ValueError:
        # A source URL is web data and can be malformed (e.g. "http://[bad"); it is then
        # shown as text, and one bad URL never stops the page.
        return False
    return scheme.lower() in WEB_URL_SCHEMES


def render_web_link(url: str, text: str) -> str:
    """A link that opens in a new tab, or the text alone when the URL isn't http(s).

    ``noopener noreferrer`` stops the opened page from reaching back into this one.
    """
    if not is_web_url(url):
        return escape(text)
    return f'<a href="{escape(url)}" target="_blank" rel="noopener noreferrer">{escape(text)}</a>'


def format_cost_usd(cost_usd: float) -> str:
    """The cost in US dollars, e.g. "$0.0241"."""
    # Four decimals: one brief costs about two US cents, so fewer would hide the differences.
    return f"${cost_usd:.4f}"


def count_with_noun(count: int, singular_noun: str, plural_noun: str) -> str:
    """The count with the right form of the noun, e.g. "1 brief" or "2 briefs"."""
    noun = singular_noun if count == 1 else plural_noun
    return f"{count} {noun}"


# --- the whole page -------------------------------------------------------------------------------


def render_review_page(
    run_details: ScriptwriterRunDetails,
    layouts: list[ReviewedBriefLayout],
    run_totals: RunTotals,
    langfuse_trace_url_for: LangfuseTraceUrlBuilder,
) -> str:
    """The whole review page, as one standalone HTML file."""
    page_parts = [render_page_header(run_details, run_totals), render_topic_list(layouts)]
    for layout in layouts:
        page_parts.append(render_brief_section(layout, langfuse_trace_url_for))
    page_body = wrap_in("main", "\n".join(page_parts), class_name="page")
    return "\n".join(
        [
            "<!doctype html>",
            '<html lang="en">',
            render_page_head(run_details),
            f"<body>\n{page_body}\n</body>",
            "</html>",
            "",
        ]
    )


def render_page_head(run_details: ScriptwriterRunDetails) -> str:
    """The page's <head>: its title and its inlined style."""
    # The viewport line lets a phone use its real width, so the columns stack there.
    return "\n".join(
        [
            "<head>",
            '<meta charset="utf-8">',
            '<meta name="viewport" content="width=device-width, initial-scale=1">',
            f"<title>Scripts: {escape(run_details.run_name)}</title>",
            f"<style>\n{REVIEW_PAGE_CSS_FILE.read_text(encoding='utf-8')}</style>",
            "</head>",
        ]
    )


# --- the top of the page --------------------------------------------------------------------------


def render_page_header(run_details: ScriptwriterRunDetails, run_totals: RunTotals) -> str:
    """The top of the page: the title, the run's name and details, and the totals."""
    header_parts = [
        "<h1>Scripts review</h1>",
        wrap_in("p", escape(run_details.run_name), class_name="run-name"),
        render_run_details(run_details),
        wrap_in("p", escape(describe_run_totals(run_totals)), class_name="run-totals"),
        render_voiceover_only_switch(),
    ]
    return wrap_in("header", "\n".join(header_parts), class_name="page-header")


def render_voiceover_only_switch() -> str:
    """The tick box that switches the page between the full view and the voiceover alone.

    It needs no JavaScript: the page's CSS checks whether this box is ticked (``:checked``)
    and hides everything but each script's voiceover when it is.
    """
    switch_box = f'<input type="checkbox" id="{VOICEOVER_ONLY_SWITCH_ID}">'
    return wrap_in("label", f"{switch_box} Show only the voiceover", class_name="view-switch")


def render_run_details(run_details: ScriptwriterRunDetails) -> str:
    """When the run started and what produced its scripts, as a list of labelled values."""
    started_at_text = run_details.started_at.strftime("%Y-%m-%d %H:%M %Z").strip()
    details = [
        ("Started", started_at_text),
        ("Model", run_details.model or NOT_RECORDED),
        ("Reasoning", run_details.reasoning_effort or NOT_RECORDED),
        ("Prompt", run_details.prompt_name_and_version or NOT_RECORDED),
    ]
    detail_rows: list[str] = []
    for detail_label, detail_value in details:
        detail_rows.append(f"<dt>{escape(detail_label)}</dt><dd>{escape(detail_value)}</dd>")
    return wrap_in("dl", "\n".join(detail_rows), class_name="run-details")


def describe_run_totals(run_totals: RunTotals) -> str:
    """The totals line, e.g. "15 briefs · 14 ok · 1 failed · cost $0.3600 (1 brief with no known
    cost)"."""
    brief_count_text = count_with_noun(run_totals.brief_count, "brief", "briefs")
    totals_text = (
        f"{brief_count_text} {MIDDLE_DOT} "
        f"{run_totals.briefs_with_script_count} ok {MIDDLE_DOT} "
        f"{run_totals.briefs_without_script_count} failed {MIDDLE_DOT} "
        f"cost {format_cost_usd(run_totals.total_known_cost_usd)}"
    )
    unknown_cost_count = run_totals.briefs_with_unknown_cost_count
    if unknown_cost_count == 0:
        return totals_text
    unknown_cost_briefs_text = count_with_noun(unknown_cost_count, "brief", "briefs")
    return f"{totals_text} ({unknown_cost_briefs_text} with no known cost)"


def render_topic_list(layouts: list[ReviewedBriefLayout]) -> str:
    """The numbered list of topics, each a link to its brief's section."""
    topic_entries: list[str] = []
    for layout in layouts:
        topic_entries.append(render_topic_list_entry(layout))
    topic_list = wrap_in("ol", "\n".join(topic_entries))
    return wrap_in("nav", f"<h2>Topics</h2>\n{topic_list}", class_name="topic-list")


def render_topic_list_entry(layout: ReviewedBriefLayout) -> str:
    """One topic as a link, with a "No script" label when the brief has no script."""
    topic_link = render_link_within_page(
        brief_section_anchor(layout.brief_number), layout.reviewed_brief.topic
    )
    if layout.has_script:
        return wrap_in("li", topic_link)
    failed_label = wrap_in("span", "No script", class_name="failed-label")
    return wrap_in("li", f"{topic_link}{failed_label}", class_name="topic-failed")


# --- one brief's section --------------------------------------------------------------------------


def render_brief_section(
    layout: ReviewedBriefLayout, langfuse_trace_url_for: LangfuseTraceUrlBuilder
) -> str:
    """One brief's section: its heading, the script beside the brief, and its footer."""
    brief_number_html = wrap_in("span", f"Brief {layout.brief_number}", class_name="brief-number")
    heading = wrap_in("h2", f"{brief_number_html} {escape(layout.reviewed_brief.topic)}")
    columns = wrap_in(
        "div",
        render_script_column(layout) + render_brief_column(layout),
        class_name="brief-columns",
    )
    section_parts = [
        heading,
        columns,
        render_brief_footer(layout.reviewed_brief, langfuse_trace_url_for),
    ]
    return wrap_in(
        "section",
        "\n".join(section_parts),
        class_name="brief-section",
        element_id=brief_section_anchor(layout.brief_number),
    )


def render_brief_footer(
    reviewed_brief: ReviewedBrief, langfuse_trace_url_for: LangfuseTraceUrlBuilder
) -> str:
    """The link to the brief's Langfuse trace, and what the brief cost."""
    if reviewed_brief.trace_id is None:
        trace_html = escape("No trace recorded")
    else:
        trace_html = render_web_link(
            langfuse_trace_url_for(reviewed_brief.trace_id), "Langfuse trace"
        )
    cost_text = "unknown"
    if reviewed_brief.cost_usd is not None:
        cost_text = format_cost_usd(reviewed_brief.cost_usd)
    cost_html = escape(f"Cost: {cost_text}")
    return wrap_in(
        "footer", f"<span>{trace_html}</span><span>{cost_html}</span>", class_name="brief-footer"
    )


# --- the script column ----------------------------------------------------------------------------


def render_script_column(layout: ReviewedBriefLayout) -> str:
    """The script: its row of code check results, its message and arc, how the model planned it
    (version 2 on), its frames and its length."""
    script = layout.reviewed_brief.script
    timed_script = layout.timed_script
    # Both are checked, though they are None together, so the type checker knows neither is.
    if script is None or timed_script is None:
        return wrap_in("div", f"<h3>Script</h3>{render_failed_script(layout.reviewed_brief)}")
    column_parts = [
        "<h3>Script</h3>",
        render_voiceover_only(script),
        render_code_checks(layout.code_check_outcomes),
        render_column_intro_line("Message", script.message),
        render_column_intro_line("Arc", script.arc),
        *list_planning_parts(script),
    ]
    for timed_frame in timed_script.timed_frames:
        column_parts.append(render_frame(layout.brief_number, timed_frame))
    column_parts.append(render_script_length(timed_script))
    return wrap_in("div", "\n".join(column_parts), class_name="script-column")


def render_voiceover_only(script: SavedScript) -> str:
    """Every frame's voiceover in order, one line each, so the voiceover reads straight through.

    Hidden in the full view; the voiceover-only view shows this block instead of the frames.
    """
    voiceover_lines: list[str] = []
    for frame in script.frames:
        voiceover_lines.append(wrap_in("p", escape(frame.voiceover)))
    return wrap_in("div", "\n".join(voiceover_lines), class_name="voiceover-only")


def render_failed_script(reviewed_brief: ReviewedBrief) -> str:
    """The "No script:" line, with the reason."""
    reason = reviewed_brief.error_detail or "no reason was recorded"
    return wrap_in("p", escape(f"No script: {reason}"), class_name="no-script")


def render_column_intro_line(label: str, text: str, *, extra_class_name: str | None = None) -> str:
    """A line at the top of a column, such as "Message  Airplane mode turns off…".

    ``extra_class_name`` names what the line holds, e.g. "script-answer", for the tests and
    the style.
    """
    class_name = "column-intro"
    if extra_class_name is not None:
        class_name = f"column-intro {extra_class_name}"
    return wrap_in("p", f"<b>{escape(label)}</b> {escape(text)}", class_name=class_name)


# --- the code checks row -------------------------------------------------------------------------
# The page runs the four code checks itself (ADR 0025). The row is not a heading element, so the
# voiceover-only view hides it with the rest of the script column.

CODE_CHECK_LABELS = {
    FACT_TAGS_EXIST_IN_BRIEF: "Fact tags exist in brief",
    LENGTH_WITHIN_60_TO_120_SECONDS: "Length 60 to 120 s",
    VOICEOVER_FITS_FRAME_DURATION: "Voiceover fits frame duration",
    ON_SCREEN_TEXT_IS_SHORT: "On-screen text is short",
}
PASS_MARK = "✓"
FAIL_MARK = "✗"
NOT_RUN_MARK = "?"


def render_code_checks(code_check_outcomes: tuple[CodeCheckOutcome, ...]) -> str:
    """A row of one box per check (✓ pass, ✗ fail, ? couldn't run), then one line per fail or
    check that couldn't run, saying why. Nothing for a failed brief, which has no checks."""
    if not code_check_outcomes:
        return ""
    boxes: list[str] = []
    reason_lines: list[str] = []
    for outcome in code_check_outcomes:
        boxes.append(render_code_check_box(outcome))
        reason_line = render_code_check_reason(outcome)
        if reason_line:
            reason_lines.append(reason_line)
    row = wrap_in("div", " ".join(boxes), class_name="code-check-row")
    return wrap_in("div", "\n".join([row, *reason_lines]), class_name="code-checks")


def render_code_check_box(outcome: CodeCheckOutcome) -> str:
    """One box: its mark and label, with the check's limit shown when hovered."""
    label = CODE_CHECK_LABELS[outcome.check_name]
    if outcome.result is None:
        mark, state_class, limit = NOT_RUN_MARK, "code-check-not-run", ""
    elif outcome.result.passed:
        mark, state_class, limit = PASS_MARK, "code-check-pass", outcome.result.limit
    else:
        mark, state_class, limit = FAIL_MARK, "code-check-fail", outcome.result.limit
    return (
        f'<span class="code-check {state_class}" title="{escape(limit)}">'
        f"{mark} {escape(label)}</span>"
    )


def render_code_check_reason(outcome: CodeCheckOutcome) -> str:
    """The line under the row for a fail ("Label (limit): reason") or a check that couldn't run;
    nothing for a pass."""
    label = CODE_CHECK_LABELS[outcome.check_name]
    if outcome.result is None:
        reason_text = f"{label}: couldn't run this check ({outcome.could_not_run_reason})"
    elif outcome.result.passed:
        return ""
    else:
        reason_text = f"{label} ({outcome.result.limit}): {outcome.result.reason}"
    return wrap_in("p", escape(reason_text), class_name="code-check-reason")


# --- how the model planned the script (version 2 on) ----------------------------------------------
# Each part is left out, with no empty heading, for a script written before the version that
# added it. None of them is a heading element: the voiceover-only view keeps the script column's
# headings, and these parts must hide there.


def list_planning_parts(script: SavedScript) -> list[str]:
    """The parts the model filled in before the frames, in the order it wrote them, leaving out
    each one the script doesn't have, so an older script gets no blank lines for them."""
    planning_parts = [
        render_hook_options(script),
        render_hook_choice_reason(script),
        render_chosen_hook(script),
        render_answer(script),
        render_closing_line(script),
        render_hard_words(script),
        render_narration(script),
    ]
    return [part for part in planning_parts if part]


def render_hook_options(script: SavedScript) -> str:
    """The three opening lines the model drafted, as a numbered list, the chosen one marked."""
    if script.hook_options is None:
        return ""
    option_items: list[str] = []
    for hook_option in script.hook_options:
        option_items.append(render_hook_option(hook_option, script.chosen_hook))
    label_line = wrap_in("p", "<b>Hook options</b>", class_name="column-intro")
    option_list = wrap_in("ol", "\n".join(option_items))
    return wrap_in("div", f"{label_line}\n{option_list}", class_name="hook-options")


def render_hook_option(hook_option: str, chosen_hook: str | None) -> str:
    """One hook option, marked "(chosen)" when the script opens with exactly it.

    The model may improve an option before using it, so then no option is marked, and the
    chosen hook's own line shows what was used.
    """
    if hook_option != chosen_hook:
        return wrap_in("li", escape(hook_option), class_name="hook-option")
    chosen_label = wrap_in("span", "(chosen)", class_name="chosen-label")
    return wrap_in(
        "li", f"{escape(hook_option)} {chosen_label}", class_name="hook-option hook-option-chosen"
    )


def render_hook_choice_reason(script: SavedScript) -> str:
    """The line "Why this hook  …": how the model compared its three options (version 3 on)."""
    if script.hook_choice_reason is None:
        return ""
    return render_column_intro_line(
        "Why this hook", script.hook_choice_reason, extra_class_name="hook-choice-reason"
    )


def render_chosen_hook(script: SavedScript) -> str:
    """The line "Chosen hook  …": the opening line the script uses."""
    if script.chosen_hook is None:
        return ""
    return render_column_intro_line(
        "Chosen hook", script.chosen_hook, extra_class_name="chosen-hook"
    )


def render_answer(script: SavedScript) -> str:
    """The line "Answer  …": the model's one-sentence answer to the topic's question."""
    if script.answer is None:
        return ""
    return render_column_intro_line("Answer", script.answer, extra_class_name="script-answer")


def render_closing_line(script: SavedScript) -> str:
    """The line "Closing line  …": the last sentence the model planned before the narration
    (version 3 on)."""
    if script.closing_line is None:
        return ""
    return render_column_intro_line(
        "Closing line", script.closing_line, extra_class_name="closing-line"
    )


def render_hard_words(script: SavedScript) -> str:
    """The hard words the model planned, each as "word: how it is said", or "none" when it
    listed none (version 3 on)."""
    if script.hard_words is None:
        return ""
    if not script.hard_words:
        return wrap_in("p", "<b>Hard words</b> none", class_name="column-intro hard-words")
    hard_word_items: list[str] = []
    for hard_word in script.hard_words:
        hard_word_items.append(
            wrap_in(
                "li",
                f"{escape(hard_word.word)}: {escape(hard_word.how_it_is_said)}",
                class_name="hard-word",
            )
        )
    label_line = wrap_in("p", "<b>Hard words</b>", class_name="column-intro")
    hard_word_list = wrap_in("ul", "\n".join(hard_word_items))
    return wrap_in("div", f"{label_line}\n{hard_word_list}", class_name="hard-words")


def render_narration(script: SavedScript) -> str:
    """The whole voiceover as the model wrote it before cutting it into frames, one paragraph
    per line (blank lines are dropped)."""
    if script.narration is None:
        return ""
    narration_parts = [wrap_in("p", "<b>Narration</b>", class_name="column-intro")]
    for narration_line in script.narration.splitlines():
        if narration_line.strip():
            narration_parts.append(
                wrap_in("p", escape(narration_line.strip()), class_name="narration-paragraph")
            )
    return wrap_in("div", "\n".join(narration_parts), class_name="narration")


def render_frame(brief_number: int, timed_frame: TimedFrame) -> str:
    """One frame: its heading, scene, voiceover, on-screen text and fact tags."""
    frame = timed_frame.frame
    frame_parts = [
        render_frame_heading(timed_frame),
        render_frame_field("Scene", frame.scene),
        render_frame_field(f"{VOICEOVER_ICON} Voiceover", frame.voiceover),
        render_frame_field(f"{ON_SCREEN_TEXT_ICON} On screen", frame.on_screen_text),
        render_fact_tags(brief_number, timed_frame.fact_tags),
    ]
    return wrap_in(
        "article",
        "\n".join(frame_parts),
        class_name="frame",
        element_id=frame_anchor(brief_number, timed_frame.frame_number),
    )


def render_frame_heading(timed_frame: TimedFrame) -> str:
    """The frame's time, number and title: "0-3s Frame 1: The hook" (with an en dash)."""
    frame_time = f"{timed_frame.start_seconds_text}{EN_DASH}{timed_frame.end_seconds_text}s"
    frame_time_html = wrap_in("span", escape(frame_time), class_name="frame-time")
    title_text = f"Frame {timed_frame.frame_number}: {timed_frame.frame.title}"
    return wrap_in("h4", f"{frame_time_html} {escape(title_text)}")


def render_frame_field(label: str, text: str) -> str:
    """One labelled field of a frame, such as its scene or voiceover."""
    label_html = wrap_in("span", escape(label), class_name="field-label")
    return wrap_in("p", f"{label_html} {escape(text)}")


def render_fact_tags(brief_number: int, fact_tags: tuple[FactTag, ...]) -> str:
    """The frame's "Facts:" line, each tag a link to its fact."""
    if not fact_tags:
        return wrap_in("p", "Facts: none", class_name="fact-tags")
    rendered_tags: list[str] = []
    for fact_tag in fact_tags:
        rendered_tags.append(render_fact_tag(brief_number, fact_tag))
    return wrap_in("p", "Facts:" + "".join(rendered_tags), class_name="fact-tags")


def render_fact_tag(brief_number: int, fact_tag: FactTag) -> str:
    """A link to the fact, or plain text when the brief has no fact with this ID."""
    if fact_tag.is_fact_in_brief:
        return render_link_within_page(
            fact_anchor(brief_number, fact_tag.fact_id), fact_tag.fact_id, class_name="fact-tag"
        )
    return wrap_in("span", escape(fact_tag.fact_id), class_name="fact-tag-unknown")


def render_script_length(timed_script: TimedScript) -> str:
    """The script's length and frame count: "Total length: 72s, 9 frames"."""
    frame_count_text = count_with_noun(timed_script.frame_count, "frame", "frames")
    length_text = f"Total length: {timed_script.total_duration_text}s, {frame_count_text}"
    return wrap_in("p", escape(length_text), class_name="script-length")


# --- the brief column -----------------------------------------------------------------------------


def render_brief_column(layout: ReviewedBriefLayout) -> str:
    """The brief: its topic and type, its facts, its caveats, and the facts the judges removed."""
    brief = layout.reviewed_brief.brief
    if brief is None:
        return wrap_in("div", f"<h3>Brief</h3>{render_unreadable_brief(layout.reviewed_brief)}")
    sources_by_id = {source.id: source for source in brief.sources}
    column_parts = [
        "<h3>Brief</h3>",
        render_column_intro_line("Topic", brief.topic),
        render_column_intro_line("Topic type", brief.topic_type),
    ]
    for fact_with_links in layout.facts_with_links:
        column_parts.append(render_fact(layout, fact_with_links, sources_by_id))
    column_parts.append(render_caveats(layout.brief_number, layout.caveats_with_fact_tags))
    column_parts.append(render_removed_facts(layout.fact_ids_removed_by_judges))
    column_parts.append(render_facts_removed_by_owner(layout.fact_ids_removed_by_owner))
    return wrap_in("div", "\n".join(column_parts), class_name="brief-column")


def render_unreadable_brief(reviewed_brief: ReviewedBrief) -> str:
    """The "This brief can't be read:" line, with the reason."""
    reason = reviewed_brief.error_detail or "no reason was recorded"
    return wrap_in(
        "p", escape(f"This brief can't be read: {reason}"), class_name="unreadable-brief"
    )


def render_fact(
    layout: ReviewedBriefLayout, fact_with_links: FactWithLinks, sources_by_id: dict[str, Source]
) -> str:
    """One fact: its ID and text, marks, quotes, sources, and the frames that use it."""
    fact = fact_with_links.fact
    fact_parts = [
        render_fact_text(fact.id, fact.text),
        render_fact_marks(fact_with_links.marks),
    ]
    for quote in fact.quotes:
        fact_parts.append(render_quote(quote))
    fact_parts.append(render_fact_sources(list_source_ids_cited_by_fact(fact), sources_by_id))
    if layout.has_script:
        # Without a script, "Not used" would say nothing about the fact.
        fact_parts.append(render_fact_usage(layout.brief_number, fact_with_links))
    return wrap_in(
        "article",
        "\n".join(fact_parts),
        class_name="fact",
        element_id=fact_anchor(layout.brief_number, fact.id),
    )


def render_fact_text(fact_id: str, fact_text: str) -> str:
    """The fact's ID in small grey letters, then its text."""
    fact_id_html = wrap_in("span", escape(fact_id), class_name="fact-id")
    return wrap_in("p", f"{fact_id_html} {escape(fact_text)}", class_name="fact-text")


def render_fact_marks(marks: FactMarks) -> str:
    """The fact's marks, each as a coloured label; nothing when it has none."""
    marks_to_show = [
        (marks.is_hook_candidate, "Hook", "mark-hook"),
        (marks.is_disputed, "Disputed", "mark-disputed"),
        (marks.is_unsure_by_judges, "Unsure (judges)", "mark-unsure"),
        (marks.is_graded_false_by_owner, "Graded false by you", "mark-graded-false"),
    ]
    rendered_marks: list[str] = []
    for is_marked, label, mark_class_name in marks_to_show:
        if is_marked:
            rendered_marks.append(
                wrap_in("span", escape(label), class_name=f"mark {mark_class_name}")
            )
    if not rendered_marks:
        return ""
    return wrap_in("p", "".join(rendered_marks), class_name="marks")


def render_quote(quote: Quote) -> str:
    """One quote from a source, as the brief gives it."""
    return wrap_in("blockquote", escape(quote.text), class_name="quote")


def render_fact_sources(source_ids: list[str], sources_by_id: dict[str, Source]) -> str:
    """The list of the sources the fact cites."""
    rendered_sources: list[str] = []
    for source_id in source_ids:
        source = sources_by_id.get(source_id)
        if source is None:
            # A fact can name a source the brief doesn't list; show its ID rather than hide it.
            rendered_sources.append(wrap_in("li", escape(f"{source_id} (not in the brief)")))
        else:
            rendered_sources.append(wrap_in("li", render_source(source)))
    return wrap_in("ul", "\n".join(rendered_sources), class_name="sources")


def render_source(source: Source) -> str:
    """The source's publisher and author, then its page title as a link: "Apple Support, Jane
    Doe: <title>"."""
    source_names = [source.publisher]
    if source.author:
        source_names.append(source.author)
    return f"{escape(', '.join(source_names))}: {render_web_link(source.url, source.title)}"


def render_fact_usage(brief_number: int, fact_with_links: FactWithLinks) -> str:
    """The line "Used in: Frame 2, Frame 5", as links back to those frames, or "Not used"."""
    if not fact_with_links.is_used_in_script:
        return wrap_in("p", "Not used", class_name="fact-usage fact-not-used")
    frame_links: list[str] = []
    for frame_number in fact_with_links.frame_numbers_using_fact:
        frame_links.append(
            render_link_within_page(
                frame_anchor(brief_number, frame_number), f"Frame {frame_number}"
            )
        )
    return wrap_in("p", "Used in: " + ", ".join(frame_links), class_name="fact-usage")


def render_caveats(
    brief_number: int, caveats_with_fact_tags: tuple[CaveatWithFactTags, ...]
) -> str:
    """The brief's caveats; nothing when it has none."""
    if not caveats_with_fact_tags:
        return ""
    rendered_caveats: list[str] = []
    for caveat_with_fact_tags in caveats_with_fact_tags:
        rendered_caveats.append(render_caveat(brief_number, caveat_with_fact_tags))
    caveat_list = wrap_in("ul", "\n".join(rendered_caveats))
    return wrap_in("div", f"<h3>Caveats</h3>\n{caveat_list}", class_name="caveats")


def render_caveat(brief_number: int, caveat_with_fact_tags: CaveatWithFactTags) -> str:
    """The caveat's text, then its facts as tags that link to them."""
    rendered_tags: list[str] = []
    for fact_tag in caveat_with_fact_tags.fact_tags:
        rendered_tags.append(render_fact_tag(brief_number, fact_tag))
    caveat_text = caveat_with_fact_tags.caveat.text
    return wrap_in("li", escape(caveat_text) + "".join(rendered_tags))


def render_facts_removed_by_owner(fact_ids_removed_by_owner: tuple[str, ...]) -> str:
    """The line "Removed: graded false by the owner: C16, C18" for a scriptwriter/v2/dev brief;
    IDs only, because the removed facts are not in the brief. Nothing when none were removed."""
    if not fact_ids_removed_by_owner:
        return ""
    removed_text = f"Removed: graded false by the owner: {', '.join(fact_ids_removed_by_owner)}"
    return wrap_in("p", escape(removed_text), class_name="removed-facts")


def render_removed_facts(fact_ids_removed_by_judges: tuple[str, ...]) -> str:
    """The line "Removed by the judges: C9"; IDs only, because the removed facts are not in the
    brief. Nothing when the judges removed none."""
    if not fact_ids_removed_by_judges:
        return ""
    removed_text = f"Removed by the judges: {', '.join(fact_ids_removed_by_judges)}"
    return wrap_in("p", escape(removed_text), class_name="removed-facts")
