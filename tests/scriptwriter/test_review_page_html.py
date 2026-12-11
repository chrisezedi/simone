"""The review page's HTML: what each brief's section shows, how its links connect, and escaping.

Pure functions, so these tests build reviewed briefs by hand (the real airplane mode brief, from
``test_review_page_layout``) or read the real experiment item fixtures (from
``test_review_page_data``). The page is parsed with the standard library's ``html.parser``, so
the tests check the page's structure and its text as a browser would read it.
"""

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from html.parser import HTMLParser

from agents.research.pipeline.schemas import GatedBrief, Source
from agents.scriptwriter.review_page_data import ReviewedBrief, SavedScript, ScriptwriterRunDetails
from agents.scriptwriter.review_page_html import render_review_page
from agents.scriptwriter.review_page_layout import add_up_run_totals, lay_out_reviewed_briefs
from agents.scriptwriter.script_form import HardWord, ScriptForm, ScriptFrame
from tests.scriptwriter.test_review_page_data import (
    marathon_failed_experiment_item,
    read_briefs_of,
    weathernext_experiment_item,
)
from tests.scriptwriter.test_review_page_layout import (
    airplane_mode_gated_brief,
    make_reviewed_brief,
)
from tests.scriptwriter.test_script_form import (
    AIRPLANE_MODE_CLOSING_LINE,
    AIRPLANE_MODE_HOOK_CHOICE_REASON,
    AIRPLANE_MODE_HOOK_OPTIONS,
    make_script_form,
)

LANGFUSE_PROJECT_URL = "https://langfuse.example/project/project-1"
RUN_DETAILS = ScriptwriterRunDetails(
    run_name="scriptwriter-baseline - 2026-11-30T14:51:10.153636Z",
    started_at=datetime(2026, 11, 30, 14, 51, 10, tzinfo=UTC),
    model="openai/gpt-6.2-sol",
    provider="openai",
    reasoning_effort="medium",
    prompt_name_and_version="scriptwriter/write_script v1",
)


def langfuse_trace_url_for(trace_id: str) -> str:
    return f"{LANGFUSE_PROJECT_URL}/traces/{trace_id}"


# --- reading the page back ----------------------------------------------------------------------


@dataclass
class PageElement:
    tag: str
    attributes: dict[str, str]
    text: str = ""  # all the text inside the element, its children's included


# Elements that never have an end tag, so they never stay open.
VOID_TAGS = {"meta", "br", "hr", "img", "input", "link"}


class PageReader(HTMLParser):
    """Collects every element of the page with its attributes, and the text a reader sees
    (the page's CSS is not text a reader sees, so it is skipped)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.elements: list[PageElement] = []
        self.open_elements: list[PageElement] = []
        self.text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes: dict[str, str] = {}
        for name, value in attrs:
            attributes[name] = value or ""
        element = PageElement(tag=tag, attributes=attributes)
        self.elements.append(element)
        if tag not in VOID_TAGS:
            self.open_elements.append(element)

    def handle_endtag(self, tag: str) -> None:
        while self.open_elements:
            closed_element = self.open_elements.pop()
            if closed_element.tag == tag:
                return

    def handle_data(self, data: str) -> None:
        if any(element.tag == "style" for element in self.open_elements):
            return
        self.text_parts.append(data)
        for open_element in self.open_elements:
            open_element.text += data


@dataclass(frozen=True)
class ParsedPage:
    """The page as a browser reads it: its elements and its text, with spaces squashed."""

    elements: list[PageElement]
    text: str

    def ids(self) -> list[str]:
        return [element.attributes["id"] for element in self.elements if "id" in element.attributes]

    def links(self) -> list[PageElement]:
        return [element for element in self.elements if element.tag == "a"]

    def links_to(self, href: str) -> list[PageElement]:
        return [link for link in self.links() if link.attributes.get("href") == href]

    def elements_with_class(self, class_name: str) -> list[PageElement]:
        found: list[PageElement] = []
        for element in self.elements:
            if class_name in element.attributes.get("class", "").split():
                found.append(element)
        return found


def squash_spaces(text: str) -> str:
    return " ".join(text.split())


def parse_page(page_html: str) -> ParsedPage:
    page_reader = PageReader()
    page_reader.feed(page_html)
    page_reader.close()
    return ParsedPage(
        elements=page_reader.elements, text=squash_spaces(" ".join(page_reader.text_parts))
    )


def render_page_for(reviewed_briefs: list[ReviewedBrief]) -> str:
    return render_review_page(
        RUN_DETAILS,
        lay_out_reviewed_briefs(reviewed_briefs),
        add_up_run_totals(reviewed_briefs),
        langfuse_trace_url_for,
    )


# --- building scripts ---------------------------------------------------------------------------


def make_frame(
    fact_ids: list[str],
    *,
    duration_seconds: float = 3,
    voiceover: str = "What does airplane mode really do?",
    title: str = "A frame",
) -> ScriptFrame:
    return ScriptFrame(
        title=title,
        duration_seconds=duration_seconds,
        scene="A phone on a tray table.",
        voiceover=voiceover,
        on_screen_text="Airplane mode?",
        facts=fact_ids,
    )


def airplane_mode_script() -> ScriptForm:
    """Frame 1 uses C9, frame 2 uses C9 and C1 and a tag that is not in the brief (C99)."""
    return make_script_form(
        message="Airplane mode turns off fewer radios than you think.",
        arc="Hook → Twist → Payoff",
        frames=[
            make_frame(["C9"], title="Hook", duration_seconds=3),
            make_frame(["C9", "C1", "C99"], title="Twist", duration_seconds=4.5),
        ],
    )


def airplane_mode_reviewed_brief(
    *,
    fact_ids_unsure_by_judges: list[str] | None = None,
    fact_ids_graded_false_by_owner: list[str] | None = None,
) -> ReviewedBrief:
    return make_reviewed_brief(
        script=airplane_mode_script(),
        fact_ids_unsure_by_judges=fact_ids_unsure_by_judges,
        fact_ids_graded_false_by_owner=fact_ids_graded_false_by_owner,
    )


def brief_with_source_url(source_id: str, url: str) -> GatedBrief:
    """The airplane mode brief with one source's URL replaced."""
    brief = airplane_mode_gated_brief()
    sources: list[Source] = []
    for source in brief.sources:
        if source.id == source_id:
            sources.append(source.model_copy(update={"url": url}))
        else:
            sources.append(source)
    return brief.model_copy(update={"sources": sources})


# --- the top of the page ------------------------------------------------------------------------


def test_the_top_of_the_page_names_the_run_and_what_produced_its_scripts() -> None:
    page = parse_page(render_page_for([airplane_mode_reviewed_brief()]))

    assert RUN_DETAILS.run_name in page.text
    assert "2026-11-30" in page.text
    assert "openai/gpt-6.2-sol" in page.text
    assert "medium" in page.text
    assert "scriptwriter/write_script v1" in page.text


def test_the_totals_show_the_counts_the_cost_and_how_many_costs_are_unknown() -> None:
    reviewed_briefs = [
        make_reviewed_brief(script=airplane_mode_script(), cost_usd=0.02),
        make_reviewed_brief(script=None, cost_usd=None),
    ]

    page = parse_page(render_page_for(reviewed_briefs))

    assert "2 briefs" in page.text
    assert "1 ok" in page.text
    assert "1 failed" in page.text
    assert "$0.0200" in page.text
    assert "1 brief with no known cost" in page.text


def test_the_topic_list_links_to_each_brief_section_and_marks_the_failed_ones() -> None:
    page = parse_page(
        render_page_for([airplane_mode_reviewed_brief(), make_reviewed_brief(script=None)])
    )

    assert len(page.links_to("#brief-1")) == 1
    assert len(page.links_to("#brief-2")) == 1
    assert len(page.elements_with_class("topic-failed")) == 1


# --- the script column --------------------------------------------------------------------------


def test_each_frame_shows_its_time_title_scene_voiceover_and_on_screen_text() -> None:
    page = parse_page(render_page_for([airplane_mode_reviewed_brief()]))

    assert "0\N{EN DASH}3s" in page.text
    assert "3\N{EN DASH}7.5s" in page.text
    assert "Twist" in page.text
    assert "A phone on a tray table." in page.text
    assert "\N{STUDIO MICROPHONE}" in page.text
    assert "What does airplane mode really do?" in page.text
    assert "\N{MEMO}" in page.text
    assert "Airplane mode?" in page.text
    assert "Airplane mode turns off fewer radios than you think." in page.text
    assert "Hook → Twist → Payoff" in page.text


def test_the_script_shows_its_total_length_and_frame_count() -> None:
    page = parse_page(render_page_for([airplane_mode_reviewed_brief()]))

    assert "7.5s" in page.text
    assert "2 frames" in page.text


def test_a_fact_tag_links_to_its_fact_in_the_same_brief() -> None:
    page = parse_page(render_page_for([airplane_mode_reviewed_brief()]))

    # One link from frame 2's tags, one from the caveat about C1 and C6.
    assert [tag_link.text for tag_link in page.links_to("#brief-1-C1")] == ["C1", "C1"]
    assert "brief-1-C1" in page.ids()


def test_a_tag_that_matches_no_fact_is_plain_text_not_a_link() -> None:
    page_html = render_page_for([airplane_mode_reviewed_brief()])
    page = parse_page(page_html)

    assert page.links_to("#brief-1-C99") == []
    unknown_tags = page.elements_with_class("fact-tag-unknown")
    assert [unknown_tag.text for unknown_tag in unknown_tags] == ["C99"]


def test_a_failed_brief_shows_no_script_with_its_reason_and_no_fact_says_not_used() -> None:
    page = parse_page(render_page_for([make_reviewed_brief(script=None)]))

    assert "No script: openrouter:write_script: credits (402)" in page.text
    assert "Not used" not in page.text
    assert page.elements_with_class("fact-usage") == []


def test_the_real_failed_brief_shows_its_credits_error() -> None:
    [failed_brief] = read_briefs_of([marathon_failed_experiment_item()])

    page = parse_page(render_page_for([failed_brief]))

    assert "No script: openrouter:write_script: credits (402)" in page.text


# --- the brief column ---------------------------------------------------------------------------


def test_the_brief_shows_its_topic_and_topic_type() -> None:
    page = parse_page(render_page_for([airplane_mode_reviewed_brief()]))

    assert "What happens to your phone when you turn on airplane mode?" in page.text
    assert "evergreen" in page.text


def test_every_fact_has_an_anchor_its_id_text_quotes_and_sources() -> None:
    brief = airplane_mode_gated_brief()
    page = parse_page(render_page_for([airplane_mode_reviewed_brief()]))

    for fact in brief.claims:
        assert f"brief-1-{fact.id}" in page.ids()
        assert squash_spaces(fact.text) in page.text
        for quote in fact.quotes:
            assert squash_spaces(quote.text) in page.text
    assert "Koh Wan Ting" in page.text  # an author


def test_a_fact_used_by_frames_links_back_to_each_of_them() -> None:
    page = parse_page(render_page_for([airplane_mode_reviewed_brief()]))

    assert "Used in" in page.text
    assert [link.text for link in page.links_to("#brief-1-frame-1")] == ["Frame 1"]
    assert [link.text for link in page.links_to("#brief-1-frame-2")] == ["Frame 2", "Frame 2"]
    assert "brief-1-frame-1" in page.ids()
    assert "brief-1-frame-2" in page.ids()


def test_a_fact_no_frame_uses_says_not_used() -> None:
    page = parse_page(render_page_for([airplane_mode_reviewed_brief()]))

    # 13 facts; only C9 and C1 are used.
    assert len(page.elements_with_class("fact-not-used")) == 11


def test_the_marks_show_hook_disputed_unsure_and_graded_false_by_you() -> None:
    reviewed_brief = airplane_mode_reviewed_brief(
        fact_ids_unsure_by_judges=["C19"], fact_ids_graded_false_by_owner=["C16", "C18"]
    )

    page = parse_page(render_page_for([reviewed_brief]))

    assert len(page.elements_with_class("mark-hook")) == 1  # C9
    assert len(page.elements_with_class("mark-disputed")) == 2  # C1 and C6
    assert len(page.elements_with_class("mark-unsure")) == 1
    assert len(page.elements_with_class("mark-graded-false")) == 2
    assert "Graded false by you" in page.text


def test_the_caveats_are_shown_with_links_to_their_facts() -> None:
    page = parse_page(render_page_for([airplane_mode_reviewed_brief()]))

    assert "The two Apple pages disagree about Bluetooth" in page.text
    assert len(page.links_to("#brief-1-C21")) == 1


def test_the_facts_removed_by_the_judges_are_listed_by_id() -> None:
    [weathernext_brief] = read_briefs_of([weathernext_experiment_item()])

    page = parse_page(render_page_for([weathernext_brief]))

    assert "Removed by the judges: C9" in page.text


def test_there_is_no_removed_line_when_the_judges_removed_nothing() -> None:
    page = parse_page(render_page_for([airplane_mode_reviewed_brief()]))

    assert "Removed by the judges" not in page.text


def test_the_page_never_shows_the_summary_angle_or_key_points() -> None:
    brief = airplane_mode_gated_brief()
    page = parse_page(render_page_for([airplane_mode_reviewed_brief()]))

    assert brief.summary is not None
    assert brief.angle is not None
    fact_texts = " ".join(fact.text for fact in brief.claims)
    hidden_texts = [brief.summary.text, brief.angle.text]
    for key_point in brief.key_points:
        # One key point is word for word the text of fact C2, so it rightly appears as C2.
        if key_point.text not in fact_texts:
            hidden_texts.append(key_point.text)
    assert len(hidden_texts) == 8
    for hidden_text in hidden_texts:
        assert squash_spaces(hidden_text) not in page.text


def test_an_unreadable_brief_gets_a_section_that_says_why() -> None:
    unreadable_brief = ReviewedBrief(
        topic="(no readable topic)",
        brief=None,
        script=None,
        storyboard_markdown=None,
        error_detail="not a valid brief (1 problem(s)); first: claims: Field required",
        trace_id=None,
        cost_usd=None,
        fact_ids_unsure_by_judges=[],
        fact_ids_graded_false_by_owner=[],
        fact_ids_removed_by_judges=[],
        fact_ids_removed_by_owner=[],
    )

    page = parse_page(render_page_for([unreadable_brief]))

    assert "brief-1" in page.ids()
    assert "not a valid brief (1 problem(s)); first: claims: Field required" in page.text
    assert "No trace recorded" in page.text


# --- the footer of each brief -------------------------------------------------------------------


def test_each_brief_links_to_its_langfuse_trace_and_shows_its_cost() -> None:
    page = parse_page(render_page_for([airplane_mode_reviewed_brief()]))

    [trace_link] = page.links_to(f"{LANGFUSE_PROJECT_URL}/traces/trace-1")
    assert trace_link.attributes["rel"] == "noopener noreferrer"
    assert "$0.0200" in page.text


def test_an_unknown_cost_says_so() -> None:
    page = parse_page(render_page_for([make_reviewed_brief(script=None, cost_usd=None)]))

    assert "Cost: unknown" in page.text


# --- links and escaping -------------------------------------------------------------------------


def test_every_id_is_unique_and_every_link_inside_the_page_has_a_target() -> None:
    """Two briefs share fact IDs, so their anchors must still differ."""
    page = parse_page(
        render_page_for([airplane_mode_reviewed_brief(), airplane_mode_reviewed_brief()])
    )

    page_ids = page.ids()
    assert len(page_ids) == len(set(page_ids))
    for link in page.links():
        href = link.attributes["href"]
        if href.startswith("#"):
            assert href.removeprefix("#") in page_ids, href


def test_a_source_with_a_web_url_links_its_title_in_a_new_tab() -> None:
    page = parse_page(render_page_for([airplane_mode_reviewed_brief()]))

    source_links = page.links_to("https://support.apple.com/en-us/108785")
    assert source_links  # S1 backs more than one fact, so its title shows more than once
    for source_link in source_links:
        assert source_link.attributes["target"] == "_blank"
        assert source_link.attributes["rel"] == "noopener noreferrer"


def test_a_source_url_that_is_not_http_or_https_is_plain_text() -> None:
    brief = brief_with_source_url("S1", "javascript:alert(1)")
    reviewed_brief = make_reviewed_brief(script=airplane_mode_script(), brief=brief)

    page_html = render_page_for([reviewed_brief])
    page = parse_page(page_html)

    assert page.links_to("javascript:alert(1)") == []
    assert "javascript:" not in page_html


def test_a_malformed_source_url_is_plain_text_and_does_not_stop_the_page() -> None:
    brief = brief_with_source_url("S1", "http://[not-a-host")
    reviewed_brief = make_reviewed_brief(script=airplane_mode_script(), brief=brief)

    page = parse_page(render_page_for([reviewed_brief]))

    assert page.links_to("http://[not-a-host") == []
    assert "brief-1-C1" in page.ids()


def test_script_tags_and_quotes_in_a_voiceover_or_a_quote_are_escaped() -> None:
    dangerous_text = '<script>alert("x")</script> & more'
    script = make_script_form(
        message="m", arc="a", frames=[make_frame(["C9"], voiceover=dangerous_text)], narration="n"
    )
    brief = airplane_mode_gated_brief()
    first_fact = brief.claims[0]
    first_quote = first_fact.quotes[0].model_copy(update={"text": dangerous_text})
    changed_fact = first_fact.model_copy(update={"quotes": [first_quote]})
    brief = brief.model_copy(update={"claims": [changed_fact, *brief.claims[1:]]})

    page_html = render_page_for([make_reviewed_brief(script=script, brief=brief)])
    page = parse_page(page_html)

    assert "<script" not in page_html
    assert "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt; &amp; more" in page_html
    # Three times: the voiceover in its frame, the same voiceover in the voiceover-only view,
    # and the quote.
    assert page_html.count("&lt;script&gt;") == 3
    assert "&amp;amp;" not in page_html  # escaped once, not twice
    assert not any(element.tag == "script" for element in page.elements)


def test_the_page_loads_nothing_from_outside_and_links_only_to_sources_and_traces() -> None:
    brief = airplane_mode_gated_brief()
    page_html = render_page_for([airplane_mode_reviewed_brief()])
    page = parse_page(page_html)

    allowed_urls = {source.url for source in brief.sources}
    allowed_urls.add(f"{LANGFUSE_PROJECT_URL}/traces/trace-1")
    for element in page.elements:
        for attribute_name in ("href", "src"):
            url = element.attributes.get(attribute_name, "")
            if url.startswith(("http:", "https:", "//")):
                assert url in allowed_urls, url
    assert not any(element.tag in ("script", "link", "iframe") for element in page.elements)
    assert "@import" not in page_html
    assert "url(" not in page_html


def test_the_page_is_one_standalone_file_with_its_style_inlined() -> None:
    page_html = render_page_for([airplane_mode_reviewed_brief()])
    page = parse_page(page_html)

    assert page_html.startswith("<!doctype html>")
    assert any(element.tag == "style" for element in page.elements)
    assert ":target" in page_html
    assert "prefers-color-scheme: dark" in page_html
    viewport = [
        element for element in page.elements if element.attributes.get("name") == "viewport"
    ]
    assert len(viewport) == 1


# --- the voiceover-only view --------------------------------------------------------------------


def voiceover_only_script() -> ScriptForm:
    """Two frames with different voiceovers, so their order can be checked."""
    return make_script_form(
        message="Airplane mode turns off fewer radios than you think.",
        arc="Hook → Twist",
        frames=[
            make_frame(["C9"], title="Hook", voiceover="Airplane mode is not what you think."),
            make_frame(["C1"], title="Twist", voiceover="Bluetooth can stay on."),
        ],
    )


def test_the_top_of_the_page_has_a_switch_to_show_only_the_voiceover() -> None:
    page = parse_page(render_page_for([airplane_mode_reviewed_brief()]))

    switches = [
        element
        for element in page.elements
        if element.tag == "input" and element.attributes.get("id") == "show-voiceover-only"
    ]
    assert len(switches) == 1
    assert switches[0].attributes.get("type") == "checkbox"
    assert "Show only the voiceover" in page.text


def test_each_script_has_its_voiceover_read_straight_through_in_frame_order() -> None:
    reviewed_brief = make_reviewed_brief(script=voiceover_only_script())
    page = parse_page(render_page_for([reviewed_brief]))

    voiceover_only_blocks = page.elements_with_class("voiceover-only")
    assert len(voiceover_only_blocks) == 1
    voiceover_text = squash_spaces(voiceover_only_blocks[0].text)
    assert voiceover_text == "Airplane mode is not what you think. Bluetooth can stay on."


def test_the_voiceover_only_block_holds_nothing_but_the_voiceover() -> None:
    page = parse_page(render_page_for([make_reviewed_brief(script=voiceover_only_script())]))

    voiceover_text = page.elements_with_class("voiceover-only")[0].text
    assert "A phone on a tray table." not in voiceover_text
    assert "Airplane mode?" not in voiceover_text
    assert "C9" not in voiceover_text


def test_a_failed_brief_has_no_voiceover_only_block() -> None:
    reviewed_brief = make_reviewed_brief(script=None)
    page = parse_page(render_page_for([reviewed_brief]))

    assert page.elements_with_class("voiceover-only") == []


def test_the_switch_hides_everything_but_the_voiceover_when_it_is_ticked() -> None:
    page_html = render_page_for([airplane_mode_reviewed_brief()])

    # The view changes with CSS alone (the page has no JavaScript), keyed on the ticked switch.
    assert "#show-voiceover-only:checked" in page_html
    assert ".voiceover-only" in page_html


# --- the hook options, the answer and the narration (version 2) --------------------------------


def version_2_script() -> ScriptForm:
    """A version-2 script whose narration has two paragraphs and a blank line between them."""
    return make_script_form(
        message="Airplane mode turns off fewer radios than you think.",
        arc="Hook → Payoff",
        frames=[make_frame(["C9"], title="Hook", voiceover="Frame voiceover only.")],
        narration="Airplane mode doesn't always turn off Bluetooth.\n\nHere's why it stays on.",
    )


def index_of_first_element_with_class(page: ParsedPage, class_name: str) -> int:
    for element_index, element in enumerate(page.elements):
        if class_name in element.attributes.get("class", "").split():
            return element_index
    raise AssertionError(f"no element with class {class_name}")


def test_a_version_2_script_lists_its_three_hook_options_and_marks_the_chosen_one() -> None:
    page = parse_page(render_page_for([make_reviewed_brief(script=version_2_script())]))

    [hook_options_block] = page.elements_with_class("hook-options")
    assert "Hook options" in hook_options_block.text
    hook_option_items = [
        element
        for element in page.elements
        if element.tag == "li" and "hook-option" in element.attributes.get("class", "").split()
    ]
    assert [squash_spaces(item.text) for item in hook_option_items] == [
        squash_spaces(f"{AIRPLANE_MODE_HOOK_OPTIONS[0]} (chosen)"),
        AIRPLANE_MODE_HOOK_OPTIONS[1],
        AIRPLANE_MODE_HOOK_OPTIONS[2],
    ]
    assert len(page.elements_with_class("hook-option-chosen")) == 1


def test_the_chosen_hook_is_shown_on_its_own_even_when_it_improves_on_every_option() -> None:
    improved_hook = "Airplane mode leaves Bluetooth on, and that's on purpose."
    script = version_2_script().model_copy(update={"chosen_hook": improved_hook})

    page = parse_page(render_page_for([make_reviewed_brief(script=script)]))

    [chosen_hook_line] = page.elements_with_class("chosen-hook")
    assert squash_spaces(chosen_hook_line.text) == f"Chosen hook {improved_hook}"
    assert page.elements_with_class("hook-option-chosen") == []


def test_a_version_2_script_shows_its_answer() -> None:
    page = parse_page(render_page_for([make_reviewed_brief(script=version_2_script())]))

    [answer_line] = page.elements_with_class("script-answer")
    assert squash_spaces(answer_line.text) == (
        "Answer Airplane mode turns off the cell radio, but Wi-Fi and Bluetooth can stay on."
    )


def test_a_version_2_script_shows_its_narration_as_paragraphs() -> None:
    page = parse_page(render_page_for([make_reviewed_brief(script=version_2_script())]))

    [narration_block] = page.elements_with_class("narration")
    narration_paragraphs: list[str] = []
    for paragraph in page.elements_with_class("narration-paragraph"):
        narration_paragraphs.append(squash_spaces(paragraph.text))
    # One paragraph per line of the narration; the blank line between them is dropped.
    assert narration_paragraphs == [
        "Airplane mode doesn't always turn off Bluetooth.",
        "Here's why it stays on.",
    ]
    assert "Narration" in narration_block.text


def test_the_hook_options_answer_and_narration_come_after_the_arc_and_before_the_frames() -> None:
    page = parse_page(render_page_for([make_reviewed_brief(script=version_2_script())]))

    arc_index = max(
        element_index
        for element_index, element in enumerate(page.elements)
        if "column-intro" in element.attributes.get("class", "").split()
        and element.text.startswith("Arc")
    )
    hook_options_index = index_of_first_element_with_class(page, "hook-options")
    answer_index = index_of_first_element_with_class(page, "script-answer")
    narration_index = index_of_first_element_with_class(page, "narration")
    first_frame_index = index_of_first_element_with_class(page, "frame")
    assert arc_index < hook_options_index < answer_index < narration_index < first_frame_index


def test_the_script_column_still_has_one_heading_so_the_new_parts_hide_in_voiceover_view() -> None:
    # The voiceover-only view hides every part of the script column but its h3 heading and the
    # voiceover, so the new parts must not bring headings of their own.
    page = parse_page(render_page_for([make_reviewed_brief(script=version_2_script())]))

    [script_column] = page.elements_with_class("script-column")
    script_column_index = page.elements.index(script_column)
    brief_column_index = index_of_first_element_with_class(page, "brief-column")
    headings_in_script_column = [
        element
        for element in page.elements[script_column_index:brief_column_index]
        if element.tag in ("h3", "h5", "h6")
    ]
    assert [element.text for element in headings_in_script_column] == ["Script"]


def test_the_voiceover_only_view_reads_the_frames_not_the_narration() -> None:
    page = parse_page(render_page_for([make_reviewed_brief(script=version_2_script())]))

    [voiceover_only_block] = page.elements_with_class("voiceover-only")
    assert squash_spaces(voiceover_only_block.text) == "Frame voiceover only."


def test_a_script_written_before_version_2_shows_no_hook_options_answer_or_narration() -> None:
    page = parse_page(render_page_for(read_briefs_of([weathernext_experiment_item()])))

    assert page.elements_with_class("frame") != []
    for version_2_class in ("hook-options", "chosen-hook", "script-answer", "narration"):
        assert page.elements_with_class(version_2_class) == [], version_2_class
    for version_2_label in ("Hook options", "Chosen hook", "Narration"):
        assert version_2_label not in page.text


def test_hook_options_the_answer_and_the_narration_are_escaped() -> None:
    dangerous_text = '<script>alert("x")</script> & more'
    script = version_2_script().model_copy(
        update={
            "hook_options": [dangerous_text, "b", "c"],
            "chosen_hook": dangerous_text,
            "answer": dangerous_text,
            "narration": dangerous_text,
        }
    )

    page_html = render_page_for([make_reviewed_brief(script=script)])
    page = parse_page(page_html)

    assert "<script" not in page_html
    # Four times: the hook option, the chosen hook, the answer and the narration.
    assert page_html.count("&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt; &amp; more") == 4
    assert not any(element.tag == "script" for element in page.elements)


# --- the hook choice reason, the closing line and the hard words (version 3) -------------------


def reviewed_brief_with_a_version_2_script() -> ReviewedBrief:
    """A reviewed brief whose script was saved by version 2: no hook choice reason, closing
    line or hard words."""
    version_2_saved_script = SavedScript.model_validate(
        version_2_script().model_dump(exclude={"hook_choice_reason", "closing_line", "hard_words"})
    )
    reviewed_brief = make_reviewed_brief(script=version_2_script())
    return replace(reviewed_brief, script=version_2_saved_script)


def test_a_version_3_script_shows_why_it_chose_its_hook() -> None:
    page = parse_page(render_page_for([make_reviewed_brief(script=version_2_script())]))

    [hook_choice_reason_line] = page.elements_with_class("hook-choice-reason")
    assert squash_spaces(hook_choice_reason_line.text) == (
        f"Why this hook {AIRPLANE_MODE_HOOK_CHOICE_REASON}"
    )


def test_a_version_3_script_shows_its_closing_line() -> None:
    page = parse_page(render_page_for([make_reviewed_brief(script=version_2_script())]))

    [closing_line] = page.elements_with_class("closing-line")
    assert squash_spaces(closing_line.text) == f"Closing line {AIRPLANE_MODE_CLOSING_LINE}"


def test_a_version_3_script_lists_its_hard_words_and_how_each_is_said() -> None:
    page = parse_page(render_page_for([make_reviewed_brief(script=version_2_script())]))

    [hard_words_block] = page.elements_with_class("hard-words")
    assert "Hard words" in hard_words_block.text
    hard_word_items = [
        squash_spaces(element.text)
        for element in page.elements
        if element.tag == "li" and "hard-word" in element.attributes.get("class", "").split()
    ]
    assert hard_word_items == ["cellular radio: the part that talks to cell towers"]


def test_a_script_with_no_hard_words_says_so() -> None:
    script = version_2_script().model_copy(update={"hard_words": []})

    page = parse_page(render_page_for([make_reviewed_brief(script=script)]))

    [hard_words_block] = page.elements_with_class("hard-words")
    assert squash_spaces(hard_words_block.text) == "Hard words none"


def test_the_version_3_parts_come_in_the_order_the_model_writes_them() -> None:
    page = parse_page(render_page_for([make_reviewed_brief(script=version_2_script())]))

    part_indexes = [
        index_of_first_element_with_class(page, class_name)
        for class_name in (
            "hook-options",
            "hook-choice-reason",
            "chosen-hook",
            "script-answer",
            "closing-line",
            "hard-words",
            "narration",
            "frame",
        )
    ]
    assert part_indexes == sorted(part_indexes)


def test_a_version_2_script_shows_no_hook_reason_closing_line_or_hard_words() -> None:
    page = parse_page(render_page_for([reviewed_brief_with_a_version_2_script()]))

    assert page.elements_with_class("hook-options") != []
    for version_3_class in ("hook-choice-reason", "closing-line", "hard-words"):
        assert page.elements_with_class(version_3_class) == [], version_3_class
    for version_3_label in ("Why this hook", "Closing line", "Hard words"):
        assert version_3_label not in page.text


def test_the_hook_reason_closing_line_and_hard_words_are_escaped() -> None:
    dangerous_text = '<script>alert("x")</script> & more'
    script = version_2_script().model_copy(
        update={
            "hook_choice_reason": dangerous_text,
            "closing_line": dangerous_text,
            "hard_words": [HardWord(word=dangerous_text, how_it_is_said=dangerous_text)],
        }
    )

    page_html = render_page_for([make_reviewed_brief(script=script)])

    assert "<script" not in page_html
    # Four times: the reason, the closing line, the hard word and how it is said.
    assert page_html.count("&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt; &amp; more") == 4


# --- the code checks row (ADR 0025: the page runs the checks itself) ------------------------------


def code_check_boxes(page: ParsedPage) -> list[str]:
    """The text of each box in the row of code check results, in order."""
    return [squash_spaces(box.text) for box in page.elements_with_class("code-check")]


def test_a_written_script_shows_a_row_of_the_four_code_checks() -> None:
    page = parse_page(render_page_for([airplane_mode_reviewed_brief()]))

    # The airplane mode script is 7.5 s long and tags C99, which isn't in the brief.
    assert code_check_boxes(page) == [
        "✗ Fact tags exist in brief",
        "✗ Length 60 to 120 s",
        "✓ Voiceover fits frame duration",
        "✓ On-screen text is short",
    ]
    assert len(page.elements_with_class("code-check-pass")) == 2
    assert len(page.elements_with_class("code-check-fail")) == 2


def test_each_fail_shows_its_reason_and_limit_under_the_row() -> None:
    page = parse_page(render_page_for([airplane_mode_reviewed_brief()]))

    fail_reasons = [
        squash_spaces(reason.text) for reason in page.elements_with_class("code-check-reason")
    ]
    assert fail_reasons == [
        "Fact tags exist in brief (every fact tag is a fact in the brief): "
        "Frame 2 tags C99, which isn't in the brief",
        "Length 60 to 120 s (60 to 120 seconds): Total length 7.5 s",
    ]


def test_the_page_no_longer_has_its_own_unknown_tags_line() -> None:
    page = parse_page(render_page_for([airplane_mode_reviewed_brief()]))

    # The fact tags check replaces it, so the page and the check can never disagree.
    assert "Tags that match no fact in the brief" not in page.text
    assert page.elements_with_class("unknown-tags") == []


def test_each_box_says_its_limit_when_hovered() -> None:
    page = parse_page(render_page_for([airplane_mode_reviewed_brief()]))

    hover_texts = [box.attributes.get("title") for box in page.elements_with_class("code-check")]
    assert hover_texts == [
        "every fact tag is a fact in the brief",
        "60 to 120 seconds",
        "at most 3 words a second",
        "at most 6 words",
    ]


def test_a_failed_brief_has_no_code_checks_row() -> None:
    page = parse_page(render_page_for([make_reviewed_brief(script=None)]))

    assert page.elements_with_class("code-checks") == []


def test_a_check_that_could_not_run_says_so_with_why() -> None:
    reviewed_brief = replace(airplane_mode_reviewed_brief(), brief=None)

    page = parse_page(render_page_for([reviewed_brief]))

    assert code_check_boxes(page)[0] == "? Fact tags exist in brief"
    assert len(page.elements_with_class("code-check-not-run")) == 1
    reasons = [
        squash_spaces(reason.text) for reason in page.elements_with_class("code-check-reason")
    ]
    assert "Fact tags exist in brief: couldn't run this check (the brief couldn't be read)" in (
        reasons
    )


def test_a_fail_reason_quoting_the_script_is_escaped() -> None:
    dangerous_text = '<script>alert("x")</script> & a lot more words here'
    script = make_script_form(
        message="m",
        arc="a",
        frames=[
            ScriptFrame(
                title="t",
                duration_seconds=70,
                scene="s",
                voiceover="v",
                on_screen_text=dangerous_text,
                facts=["C9"],
            )
        ],
    )

    page_html = render_page_for([make_reviewed_brief(script=script)])

    assert "<script" not in page_html
    assert "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;" in page_html


# --- facts removed by the owner (scriptwriter/v2/dev) ---------------------------------------------


def test_the_facts_removed_by_the_owner_are_listed_beside_the_judges_removals() -> None:
    reviewed_brief = replace(
        airplane_mode_reviewed_brief(), fact_ids_removed_by_owner=["C16", "C18"]
    )

    page = parse_page(render_page_for([reviewed_brief]))

    assert "Removed: graded false by the owner: C16, C18" in page.text


def test_there_is_no_owner_removed_line_when_the_owner_removed_nothing() -> None:
    page = parse_page(render_page_for([airplane_mode_reviewed_brief()]))

    assert "graded false by the owner" not in page.text
