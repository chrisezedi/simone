"""The card plan's free checks and code repairs, on a small hydro script with real-looking
word timings (every word takes 0.4 s unless a test slows or speeds up a frame)."""

import random

import openai

from agents.scriptwriter.script_form import ScriptForm, ScriptFrame
from agents.video.cards.card_plan import (
    CardPlan,
    PlannedCard,
    card_times,
    card_words,
    find_card_plan_problems,
    repair_card_plan,
    words_are_in_lines,
)
from agents.video.word_timing import TimedScriptWord, WordAlignment, script_words_of

HYDRO_LINES = [
    "Every dam hides a power station inside its wall.",
    "Water from the lake rushes down a steep pipe.",
    "The falling water spins a giant turbine.",
    "Hoover Dam makes about 4 billion kilowatt hours a year.",
    "So why build more dams?",
    "Because water keeps falling, and the power never stops.",
]
HYDRO_TOPIC = "How hydroelectric dams work"
SECONDS_PER_WORD = 0.4
END_PADDING_SECONDS = 0.5


def make_script(lines: list[str]) -> ScriptForm:
    frames = [
        ScriptFrame(
            title=f"Frame {number}",
            duration_seconds=4,
            scene="A dam",
            voiceover=line,
            on_screen_text="",
            facts=[],
        )
        for number, line in enumerate(lines, start=1)
    ]
    return ScriptForm(
        hook_options=["a", "b", "c"],
        hook_choice_reason="a wins",
        chosen_hook="a",
        answer="Falling water spins turbines.",
        closing_line=lines[-1],
        hard_words=[],
        narration=" ".join(lines),
        message="How hydroelectric dams make power",
        arc="Hook → End",
        frames=frames,
    )


def make_alignment(
    script: ScriptForm, seconds_per_word_by_frame: dict[int, float] | None = None
) -> WordAlignment:
    """Every script word, back to back, each taking its frame's seconds per word."""
    slower_or_faster = seconds_per_word_by_frame or {}
    words: list[TimedScriptWord] = []
    second = 0.0
    for word in script_words_of([frame.voiceover for frame in script.frames]):
        length = slower_or_faster.get(word.frame_number, SECONDS_PER_WORD)
        words.append(
            TimedScriptWord(
                frame_number=word.frame_number,
                text=word.text,
                start=round(second, 3),
                end=round(second + length, 3),
                heard="exactly",
            )
        )
        second += length
    return WordAlignment(words=words, matched_share=1.0)


def total_seconds_of(alignment: WordAlignment) -> float:
    return alignment.words[-1].end + END_PADDING_SECONDS


def make_card(card_id: str, frames: list[int], **changes: object) -> PlannedCard:
    fields: dict[str, object] = {
        "id": card_id,
        "kind": "photo",
        "frames": frames,
        "headline": "",
        "sub_line": None,
        "number": None,
        "unit": None,
        "photo_search": None,
        "picture_subject": None,
        "backup_photo_search": None,
        "arrow_part": None,
        "arrow_draw_word": None,
        "named_place_or_person": None,
        "hidden_process": None,
        "shows_border_or_map": False,
        "caption_key_words": [],
        "emphasis_word": None,
        "key": False,
    }
    fields.update(changes)
    return PlannedCard.model_validate(fields)


def good_hydro_cards() -> list[PlannedCard]:
    return [
        make_card(
            "station",
            [1],
            headline="Power station",
            sub_line="inside its wall",
            photo_search="dam power station",
            caption_key_words=["power station"],
            key=True,
        ),
        make_card(
            "pipe",
            [2, 3],
            headline="Steep pipe",
            photo_search="dam penstock pipe",
            arrow_part="the pipe",
            arrow_draw_word="pipe",
            caption_key_words=["steep pipe", "turbine"],
            key=True,
        ),
        make_card(
            "hoover",
            [4],
            kind="number",
            headline="Hoover Dam",
            number="4 billion",
            unit="kilowatt hours a year",
            named_place_or_person="Hoover Dam",
            caption_key_words=["4 billion"],
        ),
        make_card(
            "why",
            [5],
            kind="text",
            headline="Why build more dams?",
            emphasis_word="more",
            caption_key_words=["more dams"],
        ),
        make_card(
            "never",
            [6],
            headline="Power never stops",
            photo_search="hydroelectric dam spillway",
            caption_key_words=["never stops"],
            key=True,
        ),
    ]


def good_hydro_plan(**changes: object) -> CardPlan:
    fields: dict[str, object] = {
        "title": "HYDROELECTRIC DAMS",
        "parts": [[1, 2], [3, 4], [5, 6]],
        "cards": good_hydro_cards(),
    }
    fields.update(changes)
    return CardPlan.model_validate(fields)


def with_card(plan: CardPlan, index: int, **changes: object) -> CardPlan:
    cards = list(plan.cards)
    cards[index] = cards[index].model_copy(update=changes)
    return plan.model_copy(update={"cards": cards})


HYDRO_SCRIPT = make_script(HYDRO_LINES)
HYDRO_ALIGNMENT = make_alignment(HYDRO_SCRIPT)
HYDRO_TOTAL = total_seconds_of(HYDRO_ALIGNMENT)


def problems_of(plan: CardPlan, alignment: WordAlignment = HYDRO_ALIGNMENT) -> list[str]:
    return find_card_plan_problems(
        plan, HYDRO_SCRIPT, alignment, total_seconds_of(alignment), topic=HYDRO_TOPIC
    )


def repaired(plan: CardPlan, alignment: WordAlignment = HYDRO_ALIGNMENT) -> CardPlan:
    return repair_card_plan(
        plan, HYDRO_SCRIPT, alignment, total_seconds_of(alignment), topic=HYDRO_TOPIC
    )


def mentions(problems: list[str], *pieces: str) -> bool:
    return any(all(piece.lower() in problem.lower() for piece in pieces) for problem in problems)


# --- the answer format --------------------------------------------------------------------------


def count_fields_that_may_be_empty(node: object) -> int:
    if isinstance(node, dict):
        here = 1 if "anyOf" in node or isinstance(node.get("type"), list) else 0
        return here + sum(count_fields_that_may_be_empty(value) for value in node.values())
    if isinstance(node, list):
        return sum(count_fields_that_may_be_empty(value) for value in node)
    return 0


def test_the_answer_format_has_no_fields_that_may_be_null() -> None:
    """Anthropic refuses formats with many nullable fields; "none" is asked for as ""."""
    schema = openai.pydantic_function_tool(CardPlan)["function"].get("parameters", {})
    assert count_fields_that_may_be_empty(schema) == 0


def test_empty_text_in_the_answer_is_read_back_as_none() -> None:
    card = make_card("a", [1], sub_line="", number="", photo_search="", emphasis_word="")
    assert card.sub_line is None
    assert card.number is None
    assert card.photo_search is None
    assert card.emphasis_word is None


# --- helpers --------------------------------------------------------------------------------------


def test_card_words_are_the_spoken_words_of_its_frames() -> None:
    card = make_card("pipe", [2, 3])
    assert card_words(card, HYDRO_SCRIPT) == [
        *HYDRO_LINES[1].split(),
        *HYDRO_LINES[2].split(),
    ]


def test_card_words_skip_frames_that_are_not_in_the_script() -> None:
    card = make_card("odd", [0, -1, 1, 99])
    assert card_words(card, HYDRO_SCRIPT) == HYDRO_LINES[0].split()


def test_word_matching_ignores_case_and_punctuation_and_never_raises() -> None:
    lines = card_words(make_card("x", [4]), HYDRO_SCRIPT)
    assert words_are_in_lines("HOOVER dam!", lines)
    assert words_are_in_lines("four billion", lines)  # number words are digits
    assert not words_are_in_lines("Grand Coulee", lines)
    assert not words_are_in_lines("", lines)
    assert not words_are_in_lines(None, lines)
    assert not words_are_in_lines("dam", [])


def test_card_times_start_just_before_the_first_word_and_end_at_the_next_card() -> None:
    times = card_times(good_hydro_plan(), HYDRO_ALIGNMENT, HYDRO_TOTAL)
    assert times[0].start == 0.0
    second_card_start = HYDRO_ALIGNMENT.words[9].start - 0.1  # frame 2's first word
    assert abs(times[0].end - second_card_start) < 1e-6
    assert abs(times[1].start - second_card_start) < 1e-6
    assert times[-1].end == HYDRO_TOTAL


# --- the checks pass a good plan ------------------------------------------------------------------


def test_a_good_plan_has_no_problems() -> None:
    assert problems_of(good_hydro_plan()) == []


# --- frames ---------------------------------------------------------------------------------------


def test_a_frame_left_out_is_a_problem() -> None:
    plan = with_card(good_hydro_plan(), 1, frames=[2])
    assert mentions(problems_of(plan), "frame")


def test_a_frame_on_two_cards_is_a_problem() -> None:
    plan = with_card(good_hydro_plan(), 2, frames=[3, 4])
    assert mentions(problems_of(plan), "frame")


def test_frames_out_of_order_are_a_problem() -> None:
    plan = with_card(good_hydro_plan(), 1, frames=[3, 2])
    assert mentions(problems_of(plan), "frame")


def test_a_plan_whose_frames_cant_be_covered_is_not_repaired() -> None:
    """The spec: a plan that can't cover the frames fails the step with a plain reason."""
    plan = with_card(good_hydro_plan(), 1, frames=[2])
    assert mentions(problems_of(repaired(plan)), "frame")


# --- parts ----------------------------------------------------------------------------------------


def test_parts_that_skip_a_frame_are_a_problem_and_are_rebuilt() -> None:
    plan = good_hydro_plan(parts=[[1, 2], [4], [5, 6]])
    assert mentions(problems_of(plan), "part")
    assert problems_of(repaired(plan)) == []


def test_too_few_parts_for_a_long_script_are_a_problem() -> None:
    plan = good_hydro_plan(parts=[[1, 2, 3], [4, 5, 6]])
    assert mentions(problems_of(plan), "part")
    assert problems_of(repaired(plan)) == []


def test_too_many_parts_are_a_problem() -> None:
    plan = good_hydro_plan(parts=[[1], [2], [3], [4], [5], [6]])
    assert mentions(problems_of(plan), "part")
    assert problems_of(repaired(plan)) == []


def test_a_two_frame_script_may_have_one_part() -> None:
    script = make_script(HYDRO_LINES[:2])
    alignment = make_alignment(script)
    first, second = good_hydro_cards()[:2]
    second = second.model_copy(update={"frames": [2], "caption_key_words": ["steep pipe"]})
    plan = CardPlan(title="DAMS", parts=[[1, 2]], cards=[first, second])
    assert (
        find_card_plan_problems(
            plan, script, alignment, total_seconds_of(alignment), topic=HYDRO_TOPIC
        )
        == []
    )


def test_rebuilt_parts_fit_the_rules_for_every_script_length() -> None:
    for frame_count in range(1, 13):
        lines = [f"Water number {number} falls down the pipe." for number in range(frame_count)]
        script = make_script(lines)
        alignment = make_alignment(script)
        card = make_card(
            "all",
            list(range(1, frame_count + 1)),
            headline="Water falls",
            photo_search="water",
            caption_key_words=["water"],
        )
        plan = CardPlan(title="WATER", parts=[], cards=[card])
        total = total_seconds_of(alignment)
        fixed = repair_card_plan(plan, script, alignment, total, topic=HYDRO_TOPIC)
        assert find_card_plan_problems(fixed, script, alignment, total, topic=HYDRO_TOPIC) == [], (
            frame_count
        )


# --- title ----------------------------------------------------------------------------------------


def test_a_long_title_is_a_problem_and_becomes_the_topic() -> None:
    plan = good_hydro_plan(title="HOW HYDROELECTRIC DAMS MAKE POWER")
    assert mentions(problems_of(plan), "title")
    assert repaired(plan).title == "HOW HYDROELECTRIC DAMS WORK"


def test_an_empty_title_becomes_the_topic() -> None:
    plan = good_hydro_plan(title="")
    assert mentions(problems_of(plan), "title")
    fixed = repaired(plan)
    assert fixed.title == "HOW HYDROELECTRIC DAMS WORK"
    assert problems_of(fixed) == []


def test_a_title_from_the_scripts_lines_is_fine() -> None:
    assert problems_of(good_hydro_plan(title="POWER STATION")) == []
    assert problems_of(good_hydro_plan(title="TURBINE POWER")) == []  # any order


def test_a_title_with_words_not_in_the_topic_or_lines_is_a_problem() -> None:
    # The tag is on screen the whole video: a made-up word in it is never checked otherwise.
    plan = good_hydro_plan(title="SOLAR FARMS")
    assert mentions(problems_of(plan), "title", "SOLAR FARMS", "topic")
    assert repaired(plan).title == "HOW HYDROELECTRIC DAMS WORK"


def test_a_long_topic_is_cut_to_four_words_for_the_title() -> None:
    fixed = repair_card_plan(
        good_hydro_plan(title="SOLAR"),
        HYDRO_SCRIPT,
        HYDRO_ALIGNMENT,
        HYDRO_TOTAL,
        topic="Why do dams still get built today?",
    )
    assert fixed.title == "WHY DO DAMS STILL"


def test_with_no_topic_the_title_comes_from_the_lines() -> None:
    fixed = repair_card_plan(
        good_hydro_plan(title="SOLAR"), HYDRO_SCRIPT, HYDRO_ALIGNMENT, HYDRO_TOTAL, topic=" "
    )
    assert fixed.title == "DAM HIDES POWER STATION"
    assert (
        find_card_plan_problems(fixed, HYDRO_SCRIPT, HYDRO_ALIGNMENT, HYDRO_TOTAL, topic=" ") == []
    )


# --- text cards -----------------------------------------------------------------------------------


def test_more_than_one_text_card_in_three_is_a_problem() -> None:
    plan = with_card(good_hydro_plan(), 4, kind="text", key=False)
    assert mentions(problems_of(plan), "text cards")


def test_extra_text_cards_become_photo_cards_searched_by_their_headline() -> None:
    plan = with_card(good_hydro_plan(), 4, kind="text", key=False, photo_search=None)
    fixed = repaired(plan)
    assert problems_of(fixed) == []
    assert [card.kind for card in fixed.cards].count("text") == 1
    turned = next(card for card in fixed.cards if card.id == "never")
    assert turned.kind == "photo"
    assert turned.photo_search == "Power never stops"


# --- number cards ---------------------------------------------------------------------------------


def number_heavy_script() -> ScriptForm:
    return make_script(
        [
            "Dams give 16 percent of power.",
            "About 3 thousand dams in one country.",
            "Some walls reach 300 metres high.",
            "A turbine spins 90 times a minute.",
            "Water drops 200 metres in the pipe.",
            "One dam serves 8 million homes.",
            "Every dam hides a power station inside.",
            "Rivers keep turning the wheels forever.",
            "The power never stops at night.",
            "Nor in the long dry summer.",
            "That is why dams matter.",
            "And why we keep building them.",
        ]
    )


def number_heavy_plan(script: ScriptForm) -> CardPlan:
    number_words = ["16", "3", "300", "90"]
    cards = [
        make_card(
            f"n{frame}",
            [frame],
            kind="number",
            headline=script.frames[frame - 1].voiceover.split()[0].strip("."),
            number=number_words[frame - 1],
            caption_key_words=[number_words[frame - 1]],
        )
        for frame in range(1, 5)
    ]
    cards += [
        make_card(
            f"p{frame}",
            [frame],
            headline=script.frames[frame - 1].voiceover.split()[1].strip("."),
            photo_search="dam",
            caption_key_words=[script.frames[frame - 1].voiceover.split()[1].strip(".")],
        )
        for frame in range(5, 13)
    ]
    return CardPlan(title="DAMS", parts=[[1, 2, 3, 4], [5, 6, 7, 8], [9, 10, 11, 12]], cards=cards)


def test_more_than_three_number_cards_is_a_problem_and_the_extra_become_text_cards() -> None:
    script = number_heavy_script()
    alignment = make_alignment(script)
    total = total_seconds_of(alignment)
    plan = number_heavy_plan(script)
    assert mentions(
        find_card_plan_problems(plan, script, alignment, total, topic=HYDRO_TOPIC), "number cards"
    )
    fixed = repair_card_plan(plan, script, alignment, total, topic=HYDRO_TOPIC)
    assert find_card_plan_problems(fixed, script, alignment, total, topic=HYDRO_TOPIC) == []
    assert [card.kind for card in fixed.cards[:4]] == ["number", "number", "number", "text"]
    assert fixed.cards[3].number is None


def test_a_number_not_in_its_lines_is_a_problem_and_becomes_a_text_card() -> None:
    plan = with_card(good_hydro_plan(), 2, number="5 billion", caption_key_words=["Hoover"])
    assert mentions(problems_of(plan), "5 billion")
    fixed = repaired(plan)
    assert problems_of(fixed) == []
    assert fixed.cards[2].kind != "number"


def test_a_number_card_without_a_number_is_a_problem() -> None:
    plan = with_card(good_hydro_plan(), 2, number=None)
    assert mentions(problems_of(plan), "number")
    assert problems_of(repaired(plan)) == []


def test_a_number_matches_its_line_with_number_words_and_commas() -> None:
    script = make_script(
        [
            "Three gorges dam is huge.",
            "It holds back ten rivers.",
            "Its wall is 2,335 metres long.",
            "And it cost $2.3bn more than planned.",
        ]
    )
    alignment = make_alignment(script)
    cards = [
        make_card("a", [1], headline="Three gorges", photo_search="dam", caption_key_words=["dam"]),
        make_card(
            "b", [2], kind="number", headline="Rivers", number="10", caption_key_words=["ten"]
        ),
        make_card(
            "c", [3], kind="number", headline="Wall", number="2335", caption_key_words=["wall"]
        ),
        make_card(
            "d", [4], kind="number", headline="Cost", number="$2.3bn", caption_key_words=["cost"]
        ),
    ]
    plan = CardPlan(title="THREE GORGES", parts=[[1], [2], [3, 4]], cards=cards)
    problems = find_card_plan_problems(
        plan, script, alignment, total_seconds_of(alignment), topic=HYDRO_TOPIC
    )
    assert not mentions(problems, "number")
    plan = with_card(plan, 3, number="23bn")  # a decimal point is kept: 2.3 is not 23
    problems = find_card_plan_problems(
        plan, script, alignment, total_seconds_of(alignment), topic=HYDRO_TOPIC
    )
    assert mentions(problems, "23bn")


# --- headlines and sub-lines ----------------------------------------------------------------------


def test_a_headline_word_not_in_the_lines_is_a_problem_and_is_rebuilt() -> None:
    plan = with_card(good_hydro_plan(), 0, headline="Hidden generator")
    assert mentions(problems_of(plan), "Hidden generator")
    fixed = repaired(plan)
    assert problems_of(fixed) == []
    assert fixed.cards[0].headline == "dam hides power"


def test_a_headline_is_matched_ignoring_case_and_punctuation() -> None:
    plan = with_card(good_hydro_plan(), 0, headline="POWER STATION!")
    assert problems_of(plan) == []


def test_a_headline_of_more_than_four_words_is_a_problem() -> None:
    plan = with_card(good_hydro_plan(), 0, headline="Every dam hides a power station")
    assert mentions(problems_of(plan), "headline")
    assert problems_of(repaired(plan)) == []


def test_a_headline_from_stop_words_only_still_gets_rebuilt() -> None:
    script = make_script(["And so it is.", "Water falls down the steep pipe."])
    alignment = make_alignment(script)
    total = total_seconds_of(alignment)
    plan = CardPlan(
        title="DAMS",
        parts=[[1, 2]],
        cards=[
            make_card("a", [1], headline="Nothing", caption_key_words=["so"]),
            make_card(
                "b", [2], headline="Steep pipe", photo_search="pipe", caption_key_words=["pipe"]
            ),
        ],
    )
    fixed = repair_card_plan(plan, script, alignment, total, topic=HYDRO_TOPIC)
    assert find_card_plan_problems(fixed, script, alignment, total, topic=HYDRO_TOPIC) == []
    assert fixed.cards[0].headline == "And so it"


def test_a_sub_line_word_not_in_the_lines_is_a_problem_and_is_dropped() -> None:
    plan = with_card(good_hydro_plan(), 0, sub_line="behind the concrete")
    assert mentions(problems_of(plan), "behind the concrete")
    fixed = repaired(plan)
    assert problems_of(fixed) == []
    assert fixed.cards[0].sub_line is None


def test_a_good_sub_line_is_kept() -> None:
    assert repaired(good_hydro_plan()).cards[0].sub_line == "inside its wall"


# --- key cards ------------------------------------------------------------------------------------


def test_more_than_four_key_cards_is_a_problem_and_the_first_four_are_kept() -> None:
    script = number_heavy_script()
    alignment = make_alignment(script)
    total = total_seconds_of(alignment)
    plan = number_heavy_plan(script)
    all_photo_and_key = [
        card.model_copy(
            update={"kind": "photo", "number": None, "photo_search": "dam", "key": True}
        )
        for card in plan.cards
    ]
    plan = plan.model_copy(update={"cards": all_photo_and_key})
    assert mentions(
        find_card_plan_problems(plan, script, alignment, total, topic=HYDRO_TOPIC), "key cards"
    )
    fixed = repair_card_plan(plan, script, alignment, total, topic=HYDRO_TOPIC)
    assert find_card_plan_problems(fixed, script, alignment, total, topic=HYDRO_TOPIC) == []
    assert [card.id for card in fixed.cards if card.key] == ["n1", "n2", "n3", "n4"]


def test_a_key_card_that_is_not_a_photo_card_is_a_problem_and_loses_its_key() -> None:
    plan = with_card(good_hydro_plan(), 3, key=True)
    assert mentions(problems_of(plan), "key")
    fixed = repaired(plan)
    assert problems_of(fixed) == []
    assert not fixed.cards[3].key


# --- card length ----------------------------------------------------------------------------------


def test_a_card_shorter_than_1_2_seconds_is_a_problem_and_merges_into_the_card_before() -> None:
    alignment = make_alignment(HYDRO_SCRIPT, {5: 0.2})  # frame 5: five words in 1.0 s
    assert mentions(problems_of(good_hydro_plan(), alignment), "short")
    fixed = repaired(good_hydro_plan(), alignment)
    assert problems_of(fixed, alignment) == []
    assert [card.frames for card in fixed.cards] == [[1], [2, 3], [4, 5], [6]]
    assert fixed.cards[2].id == "hoover"


def test_a_too_short_first_card_merges_forward() -> None:
    alignment = make_alignment(HYDRO_SCRIPT, {1: 0.1})  # frame 1: nine words in 0.9 s
    assert mentions(problems_of(good_hydro_plan(), alignment), "short")
    fixed = repaired(good_hydro_plan(), alignment)
    assert problems_of(fixed, alignment) == []
    assert fixed.cards[0].frames == [1, 2, 3]
    assert fixed.cards[0].id == "pipe"


# --- photo search ---------------------------------------------------------------------------------


def test_a_photo_card_without_a_search_is_a_problem_and_searches_by_its_headline() -> None:
    plan = with_card(good_hydro_plan(), 0, photo_search=None)
    assert mentions(problems_of(plan), "search")
    fixed = repaired(plan)
    assert problems_of(fixed) == []
    assert fixed.cards[0].photo_search == "Power station"


# --- words picked from the lines (council change 1) -----------------------------------------------


def test_a_caption_key_word_not_in_the_lines_is_a_problem_and_is_dropped() -> None:
    plan = with_card(good_hydro_plan(), 1, caption_key_words=["penstock", "turbine"])
    assert mentions(problems_of(plan), "penstock")
    fixed = repaired(plan)
    assert problems_of(fixed) == []
    assert fixed.cards[1].caption_key_words == ["turbine"]


def test_a_card_left_without_key_words_gets_its_first_content_word() -> None:
    plan = with_card(good_hydro_plan(), 0, caption_key_words=["generator"])
    fixed = repaired(plan)
    assert problems_of(fixed) == []
    assert fixed.cards[0].caption_key_words == ["dam"]


def test_more_than_three_caption_key_words_is_a_problem() -> None:
    plan = with_card(good_hydro_plan(), 0, caption_key_words=["dam", "power", "station", "wall"])
    assert mentions(problems_of(plan), "key words")
    assert repaired(plan).cards[0].caption_key_words == ["dam", "power", "station"]


def test_an_emphasis_word_not_in_the_lines_is_a_problem_and_is_dropped() -> None:
    plan = with_card(good_hydro_plan(), 3, emphasis_word="bigger")
    assert mentions(problems_of(plan), "bigger")
    fixed = repaired(plan)
    assert problems_of(fixed) == []
    assert fixed.cards[3].emphasis_word is None


def test_an_emphasis_word_on_a_photo_card_is_a_problem() -> None:
    plan = with_card(good_hydro_plan(), 0, emphasis_word="power")
    assert mentions(problems_of(plan), "emphasis")
    assert repaired(plan).cards[0].emphasis_word is None


def test_an_arrow_draw_word_not_in_the_lines_is_a_problem_and_is_dropped() -> None:
    plan = with_card(good_hydro_plan(), 1, arrow_draw_word="penstock")
    assert mentions(problems_of(plan), "penstock")
    fixed = repaired(plan)
    assert problems_of(fixed) == []
    assert fixed.cards[1].arrow_draw_word is None


# --- card ids -------------------------------------------------------------------------------------


def test_two_cards_with_one_id_is_a_problem_and_the_second_is_renamed() -> None:
    plan = with_card(good_hydro_plan(), 4, id="station")
    assert mentions(problems_of(plan), "station")
    fixed = repaired(plan)
    assert problems_of(fixed) == []
    assert len({card.id for card in fixed.cards}) == len(fixed.cards)


# --- repairs, across many made-up plans -----------------------------------------------------------

VOCABULARY = [
    "the", "a", "and", "of", "water", "dam", "turbine", "spins", "power", "river", "pipe",
    "falls", "12", "300", "million", "wall", "lake", "why", "so", "it", "is", "Nigeria's",
]  # fmt: skip
JUNK = ["generator", "penstock", "999", "Grand Coulee", "", "concrete wall", "dam"]


def random_script(chooser: random.Random) -> ScriptForm:
    frame_count = chooser.randint(1, 9)
    lines = [
        " ".join(chooser.choice(VOCABULARY) for _ in range(chooser.randint(1, 9))) + "."
        for _ in range(frame_count)
    ]
    if frame_count > 1 and chooser.random() < 0.2:
        lines[chooser.randrange(frame_count)] = "—"  # a frame with no spoken words
    return make_script(lines)


def random_text(chooser: random.Random, lines: list[str]) -> str:
    if lines and chooser.random() < 0.6:
        return " ".join(chooser.choice(lines) for _ in range(chooser.randint(1, 5)))
    return chooser.choice(JUNK)


def random_plan(chooser: random.Random, script: ScriptForm) -> CardPlan:
    frame_numbers = list(range(1, len(script.frames) + 1))
    groups: list[list[int]] = [[frame_numbers[0]]]
    for number in frame_numbers[1:]:
        if chooser.random() < 0.6:
            groups.append([number])
        else:
            groups[-1].append(number)
    cards: list[PlannedCard] = []
    for index, frames in enumerate(groups):
        lines = [word for frame in frames for word in script.frames[frame - 1].voiceover.split()]
        cards.append(
            make_card(
                chooser.choice([f"card{index}", "same"]),
                frames,
                kind=chooser.choice(["photo", "photo", "text", "number"]),
                headline=random_text(chooser, lines),
                sub_line=chooser.choice([None, random_text(chooser, lines)]),
                number=chooser.choice([None, random_text(chooser, lines)]),
                photo_search=chooser.choice([None, "dam"]),
                arrow_draw_word=chooser.choice([None, random_text(chooser, lines)]),
                caption_key_words=[
                    random_text(chooser, lines) for _ in range(chooser.randint(0, 5))
                ],
                emphasis_word=chooser.choice([None, random_text(chooser, lines)]),
                key=chooser.random() < 0.6,
                hidden_process=chooser.choice([None, "Water spins a wheel."]),
                arrow_part=chooser.choice([None, "blades"]),
            )
        )
    parts = chooser.choice([[frame_numbers], [[number] for number in frame_numbers], []])
    title = " ".join(chooser.choice(VOCABULARY) for _ in range(chooser.randint(0, 6)))
    return CardPlan(title=title, parts=parts, cards=cards)


def test_a_repaired_plan_always_passes_the_checks() -> None:
    for seed in range(400):
        chooser = random.Random(seed)
        script = random_script(chooser)
        alignment = make_alignment(
            script,
            {number: chooser.choice([0.05, 0.15, 0.4]) for number in range(1, 10)},
        )
        total = max(total_seconds_of(alignment), 2.0)
        plan = random_plan(chooser, script)
        topic = chooser.choice([HYDRO_TOPIC, "", "Nigeria's dams", "—"])
        before = plan.model_copy(deep=True)
        fixed = repair_card_plan(plan, script, alignment, total, topic=topic)
        assert find_card_plan_problems(fixed, script, alignment, total, topic=topic) == [], seed
        assert repair_card_plan(fixed, script, alignment, total, topic=topic) == fixed, seed
        assert plan == before, seed  # the plan given is never changed


def test_a_good_plan_is_left_as_it_is() -> None:
    assert repaired(good_hydro_plan()) == good_hydro_plan()


def test_a_hidden_process_is_only_for_a_photo_card_with_no_arrow_and_not_key() -> None:
    plan = good_hydro_plan()
    photo = next(i for i, card in enumerate(plan.cards) if card.kind == "photo")
    words = next(i for i, card in enumerate(plan.cards) if card.kind != "photo")
    unseen = "Water spins a wheel."
    fine = with_card(
        plan, photo, hidden_process=unseen, arrow_part=None, arrow_draw_word=None, key=False
    )
    assert problems_of(fine) == []
    assert repaired(fine) == fine
    pointing = with_card(plan, photo, hidden_process=unseen, arrow_part="blades")
    assert mentions(problems_of(pointing), "hidden process", "arrow")
    assert repaired(pointing).cards[photo].arrow_part is None
    key = with_card(plan, photo, hidden_process=unseen, key=True)
    assert mentions(problems_of(key), "hidden process", "key")
    assert not repaired(key).cards[photo].key
    on_words = with_card(plan, words, hidden_process=unseen)
    assert mentions(problems_of(on_words), "hidden process", "only photo cards")
    assert repaired(on_words).cards[words].hidden_process is None


def test_at_most_three_cards_may_have_a_hidden_process() -> None:
    script = make_script([f"The water turns wheel number {n} today." for n in range(1, 7)])
    alignment = make_alignment(script)
    cards = [
        make_card(
            f"wheel{n}", [n], headline="water turns", photo_search="water wheel",
            caption_key_words=["water"], hidden_process="Water spins a wheel.",
        )
        for n in range(1, 7)
    ]  # fmt: skip
    plan = CardPlan(title="WATER WHEELS", parts=[[1, 2], [3, 4], [5, 6]], cards=cards)
    total = total_seconds_of(alignment)
    problems = find_card_plan_problems(plan, script, alignment, total, topic="Water wheels")
    assert mentions(problems, "6 cards with a hidden process")
    fixed = repair_card_plan(plan, script, alignment, total, topic="Water wheels")
    assert [bool(card.hidden_process) for card in fixed.cards] == [True] * 3 + [False] * 3
