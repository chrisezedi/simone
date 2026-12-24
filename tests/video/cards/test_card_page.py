"""The editorial-stack page: what ``build_card_project`` writes for a small hydro script whose
every word takes 0.5 s."""

import json
import re
from pathlib import Path

import pytest

from agents.scriptwriter.script_form import ScriptForm, ScriptFrame
from agents.video.cards.card_page import (
    CARD_HEIGHT_PX,
    CARD_WIDTH_PX,
    GSAP_URL,
    ArrowTip,
    CardPhoto,
    arrow_shape,
    build_card_project,
    card_video_seconds,
    headline_layout,
    is_plain_quantity,
    takeaway_layout,
)
from agents.video.cards.card_plan import CardPlan, PlannedCard, card_times
from agents.video.cards.diagram_page import DiagramDrawing
from agents.video.cards.headline_widths import headline_text_width_px
from agents.video.word_timing import TimedScriptWord, WordAlignment, script_words_of

HYDRO_LINES = [
    "A dam can make electricity without using up the water.",
    "So what does it get from the water instead?",
    "Start where the dam holds back river water.",
    "Hoover Dam makes 4,000 megawatts at its peak.",
    "The water rushes down a large pipe.",
    "It pushes against the blades of a wheel.",
]
SECONDS_PER_WORD = 0.5
END_PADDING_SECONDS = 0.6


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


def make_alignment(script: ScriptForm) -> WordAlignment:
    words: list[TimedScriptWord] = []
    second = 0.0
    for word in script_words_of([frame.voiceover for frame in script.frames]):
        words.append(
            TimedScriptWord(
                frame_number=word.frame_number,
                text=word.text,
                start=round(second, 3),
                end=round(second + SECONDS_PER_WORD, 3),
                heard="exactly",
            )
        )
        second += SECONDS_PER_WORD
    return WordAlignment(words=words, matched_share=1.0)


def make_card(card_id: str, frames: list[int], **changes: object) -> PlannedCard:
    fields: dict[str, object] = {
        "id": card_id,
        "kind": "photo",
        "frames": frames,
        "headline": "Dam",
        "sub_line": None,
        "number": None,
        "unit": None,
        "photo_search": "dam",
        "picture_subject": None,
        "hidden_process": None,
        "backup_photo_search": None,
        "arrow_part": None,
        "arrow_draw_word": None,
        "named_place_or_person": None,
        "shows_border_or_map": False,
        "caption_key_words": ["dam"],
        "emphasis_word": None,
        "key": False,
    }
    fields.update(changes)
    return PlannedCard.model_validate(fields)


def hydro_plan(**changes_by_card: dict[str, object]) -> CardPlan:
    cards = [
        make_card("dam", [1], headline="Electricity", caption_key_words=["electricity"], key=True),
        make_card(
            "question",
            [2],
            kind="text",
            headline="What does it get?",
            emphasis_word="get",
            photo_search=None,
            caption_key_words=["instead"],
        ),
        make_card("lake", [3], headline="Holds back", caption_key_words=["holds"], key=True),
        make_card(
            "power",
            [4],
            kind="number",
            headline="4,000 megawatts",
            number="4,000",
            unit="megawatts at its peak",
            photo_search=None,
            caption_key_words=["megawatts"],
        ),
        make_card("pipe", [5], headline="A large pipe", caption_key_words=["pipe"], key=True),
        make_card("blades", [6], headline="Blades", caption_key_words=["blades"], key=True),
    ]
    changed = [card.model_copy(update=changes_by_card.get(card.id, {})) for card in cards]
    return CardPlan(title="HYDROELECTRIC DAMS", parts=[[1, 2], [3, 4], [5, 6]], cards=changed)


def photos_for(*card_ids: str) -> dict[str, CardPhoto | None]:
    return {
        card_id: CardPhoto(file=f"{card_id}.jpg", credit=f"Photo: {card_id} maker · CC BY 4.0")
        for card_id in card_ids
    }


def build(
    tmp_path: Path,
    plan: CardPlan | None = None,
    pictures: dict[str, CardPhoto | None] | None = None,
    lines: list[str] | None = None,
    arrow_tips: dict[str, ArrowTip] | None = None,
    diagrams: dict[str, DiagramDrawing] | None = None,
) -> tuple[str, ScriptForm, WordAlignment, float]:
    script = make_script(lines or HYDRO_LINES)
    alignment = make_alignment(script)
    total_seconds = alignment.words[-1].end + END_PADDING_SECONDS
    pictures_dir = tmp_path / "pictures"
    pictures_dir.mkdir(exist_ok=True)
    chosen_pictures = (
        pictures if pictures is not None else photos_for("dam", "lake", "pipe", "blades")
    )
    for photo in chosen_pictures.values():
        if photo is not None:
            (pictures_dir / photo.file).write_bytes(b"jpeg")
            if photo.clip_file is not None:
                (pictures_dir / photo.clip_file).write_bytes(b"mp4")
    audio_path = tmp_path / "voice.wav"
    audio_path.write_bytes(b"RIFF")
    project_dir = tmp_path / "project"
    build_card_project(
        project_dir,
        plan=plan or hydro_plan(),
        script=script,
        alignment=alignment,
        total_seconds=total_seconds,
        pictures=chosen_pictures,
        pictures_dir=pictures_dir,
        audio_path=audio_path,
        arrow_tips=arrow_tips,
        diagrams=diagrams,
    )
    return (project_dir / "index.html").read_text(), script, alignment, total_seconds


def scene_tags(page: str) -> list[str]:
    return re.findall(r'<div id="scene-\d+"[^>]*>', page)


def attribute(tag: str, name: str) -> str:
    found = re.search(rf'{name}="([^"]*)"', tag)
    assert found is not None, f"{name} missing from {tag}"
    return found.group(1)


def test_every_card_appears_with_its_start_and_length(tmp_path: Path) -> None:
    page, _, alignment, total_seconds = build(tmp_path)
    times = card_times(hydro_plan(), alignment, total_seconds)

    tags = scene_tags(page)

    assert len(tags) == 6
    for tag, time in zip(tags, times, strict=True):
        assert float(attribute(tag, "data-start")) == pytest.approx(time.start, abs=0.011)
        assert float(attribute(tag, "data-duration")) == pytest.approx(
            time.end - time.start, abs=0.021
        )
        assert "clip" in attribute(tag, "class")


def test_the_cards_have_their_kinds(tmp_path: Path) -> None:
    page, *_ = build(tmp_path)

    kinds = [attribute(tag, "data-card-kind") for tag in scene_tags(page)]

    assert kinds == ["photo", "text", "photo", "number", "photo", "photo"]


def test_a_photo_card_without_a_photo_becomes_a_text_card(tmp_path: Path) -> None:
    pictures = photos_for("dam", "pipe", "blades")
    pictures["lake"] = None

    page, *_ = build(tmp_path, pictures=pictures)

    kinds = [attribute(tag, "data-card-kind") for tag in scene_tags(page)]
    assert kinds == ["photo", "text", "text", "number", "photo", "photo"]
    assert "lake.jpg" not in page
    assert page.count('class="pile-card"') == 3


# --- cards without their own photo keep one on screen ----------------------------------------


def scene_markup(page: str, index: int) -> str:
    """Everything inside one card's scene, up to the next scene or the pile."""
    after = page.split(f'<div id="scene-{index}" class="scene clip"', 1)[1]
    return re.split(r'<div id="(?:scene-\d+|stack)" class="scene', after)[0]


def test_the_photos_are_never_hidden_while_a_text_or_number_card_shows(tmp_path: Path) -> None:
    page, *_ = build(tmp_path)

    assert 'tl.set("#stack"' not in page


def test_a_text_card_sits_under_the_photo_before_it_with_that_photos_credit(
    tmp_path: Path,
) -> None:
    page, *_ = build(tmp_path)

    question = scene_markup(page, 1)
    assert "Photo: dam maker · CC BY 4.0" in question
    assert 'id="headline-1"' in question and "top: 960px" in question
    assert "big-question" not in question  # it would cover the photo


def test_a_number_card_sits_under_the_photo_before_it(tmp_path: Path) -> None:
    page, *_ = build(tmp_path)

    power = scene_markup(page, 3)
    assert "Photo: lake maker · CC BY 4.0" in power
    number_top = re.search(r'id="number-3"[^>]*top: (\d+)px', power)
    unit_top = re.search(r'id="unit-3"[^>]*top: (\d+)px', power)
    assert number_top is not None and int(number_top.group(1)) >= 940
    assert unit_top is not None and int(unit_top.group(1)) > int(number_top.group(1))


def test_a_photo_card_that_found_no_photo_keeps_the_one_before_it(tmp_path: Path) -> None:
    pictures = photos_for("dam", "pipe", "blades")
    pictures["lake"] = None

    page, *_ = build(tmp_path, pictures=pictures)

    assert "Photo: dam maker · CC BY 4.0" in scene_markup(page, 2)


def test_a_first_card_without_a_photo_shows_the_first_photo_to_come(tmp_path: Path) -> None:
    pictures = photos_for("lake", "pipe", "blades")
    pictures["dam"] = None

    page, *_ = build(tmp_path, pictures=pictures)

    assert "Photo: lake maker · CC BY 4.0" in scene_markup(page, 0)
    landing = re.search(r'tl\.fromTo\("#pile-card-2", .*\}, ([\d.]+)\);', page)
    assert landing is not None and float(landing.group(1)) < 0.5


def test_a_kept_photo_keeps_moving_slowly(tmp_path: Path) -> None:
    page, *_ = build(tmp_path)

    # in on its own card, then back out under the question
    assert re.search(r'tl\.fromTo\("#pile-card-0 \.photo > \*", .*scale: 1\.14', page)
    assert re.search(r'tl\.to\("#pile-card-0 \.photo > \*", \{scale: 1\.0', page)


def test_an_arrow_goes_when_its_photo_is_kept_for_the_next_card(tmp_path: Path) -> None:
    page, *_ = build(tmp_path, arrow_tips={"lake": ArrowTip(x=400, y=300)})

    assert re.search(r'tl\.to\("#pile-card-2 \.arrow", \{opacity: 0', page)


def test_a_video_with_no_photo_at_all_shows_its_words_alone(tmp_path: Path) -> None:
    pictures: dict[str, CardPhoto | None] = dict.fromkeys(("dam", "lake", "pipe", "blades"))

    page, *_ = build(tmp_path, pictures=pictures)

    assert 'class="pile-card"' not in page
    assert 'id="scene-1-question"' in page and "top: 420px" in page


def test_a_stand_in_photo_says_on_the_photo_what_it_really_shows(tmp_path: Path) -> None:
    pictures = photos_for("dam", "lake", "pipe", "blades")
    pictures["lake"] = CardPhoto(
        file="lake.jpg", credit="Photo: A · CC0", stand_in_label="Lake Powell, Utah"
    )

    page, *_ = build(tmp_path, pictures=pictures)

    assert page.count('class="stand-in-label"') == 1
    assert "Shown: Lake Powell, Utah</div>" in page


def test_the_video_runs_three_seconds_past_the_voice(tmp_path: Path) -> None:
    page, _, _, total_seconds = build(tmp_path)

    assert card_video_seconds(total_seconds) == pytest.approx(total_seconds + 3.0)
    root = re.search(r'data-composition-id="main"[^>]*', page)
    assert root is not None
    assert float(attribute(root.group(0), "data-duration")) == pytest.approx(
        total_seconds + 3.0, abs=0.01
    )


def test_the_topic_tag_shows_the_title_and_the_part_count(tmp_path: Path) -> None:
    page, *_ = build(tmp_path)

    assert "HYDROELECTRIC DAMS" in page
    assert re.findall(r'<span id="part-(\d)" class="part-number">(\d)</span>', page) == [
        ("1", "1"),
        ("2", "2"),
        ("3", "3"),
    ]
    assert "/ 3" in page


def test_the_part_number_changes_at_part_boundaries(tmp_path: Path) -> None:
    page, _, alignment, total_seconds = build(tmp_path)
    times = card_times(hydro_plan(), alignment, total_seconds)

    shown_at = {
        int(part): float(second)
        for part, second in re.findall(r'tl\.set\("#part-(\d)", \{opacity: 1\}, ([\d.]+)\)', page)
    }
    hidden_at = {
        int(part): float(second)
        for part, second in re.findall(r'tl\.set\("#part-(\d)", \{opacity: 0\}, ([\d.]+)\)', page)
    }

    # parts start on frames 1, 3 and 5, which are the first frames of cards 1, 3 and 5
    assert shown_at == pytest.approx({1: 0.0, 2: times[2].start, 3: times[4].start}, abs=0.01)
    assert hidden_at == pytest.approx({1: times[2].start, 2: times[4].start}, abs=0.01)


def test_a_cards_key_words_are_highlighted_in_the_captions(tmp_path: Path) -> None:
    page, *_ = build(tmp_path)

    highlighted = re.findall(
        r'<span id="caption-\d+-\d+" class="caption-word key">([^<]*)</span>', page
    )

    assert [word.strip(".,?") for word in highlighted] == [
        "electricity",
        "instead",
        "holds",
        "megawatts",
        "pipe",
        "blades",
    ]


def test_a_key_word_is_highlighted_only_on_its_own_card(tmp_path: Path) -> None:
    plan = hydro_plan(dam={"caption_key_words": ["water"]})

    page, *_ = build(tmp_path, plan=plan)

    highlighted = re.findall(r'class="caption-word key">([^<]*)</span>', page)
    # "water" is said on frames 1, 2 and 3, but only frame 1 is the dam card's
    assert [word.strip(".,?") for word in highlighted].count("water") == 1


def fan_scales(page: str) -> list[str]:
    return re.findall(r'tl\.to\("#pile-card-\d+", \{x: [-\d.]+, y: [-\d.]+, scale: ([\d.]+)', page)


def test_four_key_photo_cards_fan_out_in_a_grid(tmp_path: Path) -> None:
    page, *_ = build(tmp_path)

    assert fan_scales(page) == ["0.47"] * 4


def test_three_key_photo_cards_fan_out_in_a_row(tmp_path: Path) -> None:
    pictures = photos_for("dam", "lake", "pipe")
    pictures["blades"] = None

    page, *_ = build(tmp_path, pictures=pictures)

    assert fan_scales(page) == ["0.36"] * 3


def test_one_key_photo_card_has_no_fan(tmp_path: Path) -> None:
    pictures: dict[str, CardPhoto | None] = {
        **photos_for("dam"),
        "lake": None,
        "pipe": None,
        "blades": None,
    }

    page, *_ = build(tmp_path, pictures=pictures)

    assert fan_scales(page) == []


def test_the_takeaway_is_the_scripts_last_sentence(tmp_path: Path) -> None:
    lines = [*HYDRO_LINES[:-1], "It pushes the blades. That spins the wheel!"]

    page, *_ = build(tmp_path, lines=lines)

    assert re.search(
        r'<div id="takeaway" class="takeaway" style="font-size: 72px">That spins the wheel!</div>',
        page,
    )


# The takeaway starts at 1180 px; it must end above the page's bottom margin (1840 px), with
# 72 px type at 1.1 line height: about 8 lines of 26 characters.
TAKEAWAY_TOP_PX = 1180
TAKEAWAY_BOTTOM_PX = 1840


def fits_above_the_bottom(font_px: int, line_count: int) -> bool:
    return TAKEAWAY_TOP_PX + line_count * font_px * 1.1 <= TAKEAWAY_BOTTOM_PX


def test_a_short_takeaway_keeps_its_72_px_type() -> None:
    layout = takeaway_layout("That spins the wheel!")
    assert (layout.font_px, layout.line_count) == (72, 1)


def test_eight_lines_at_72_px_still_fit() -> None:
    sentence = " ".join(["water falls"] * 16)  # 191 characters: 8 lines of up to 26
    layout = takeaway_layout(sentence)
    assert layout.font_px == 72
    assert fits_above_the_bottom(layout.font_px, layout.line_count)


def test_a_long_takeaway_shrinks_until_it_fits_above_the_bottom() -> None:
    sentence = " ".join(["the falling water spins a giant turbine"] * 8)  # 319 characters
    layout = takeaway_layout(sentence)
    assert 48 <= layout.font_px < 72
    assert fits_above_the_bottom(layout.font_px, layout.line_count)


def test_a_very_long_takeaway_stops_shrinking_at_48_px() -> None:
    assert takeaway_layout(" ".join(["turbine"] * 200)).font_px == 48


def test_the_page_uses_the_shrunk_takeaway_size(tmp_path: Path) -> None:
    last = "And " + " ".join(["the falling water spins a giant turbine"] * 8) + "."
    page, *_ = build(tmp_path, lines=[*HYDRO_LINES[:-1], last])
    expected = takeaway_layout(last).font_px
    assert expected < 72
    assert f'class="takeaway" style="font-size: {expected}px"' in page


def test_a_text_card_shows_its_emphasis_word(tmp_path: Path) -> None:
    page, *_ = build(tmp_path)

    assert "<em>get?</em>" in page or "<em>get</em>?" in page


@pytest.mark.parametrize(
    ("number", "counts"),
    [
        ("4,000", True),
        ("250", True),
        ("2.5", True),
        ("40%", True),
        ("1972", False),
        ("$2.3bn", False),
        ("4 billion", False),
        ("one in ten", False),
        ("3:1", False),
    ],
)
def test_only_plain_quantities_count_up(number: str, counts: bool) -> None:
    assert is_plain_quantity(number) is counts


def number_line(year_or_money: str) -> str:
    return f"Hoover Dam opened in {year_or_money} at its peak."


@pytest.mark.parametrize("number", ["1972", "$2.3bn"])
def test_a_year_or_money_shows_without_counting(tmp_path: Path, number: str) -> None:
    lines = [*HYDRO_LINES]
    lines[3] = number_line(number)
    plan = hydro_plan(power={"number": number, "unit": "opened"})

    page, *_ = build(tmp_path, plan=plan, lines=lines)

    assert 'countUp("#number-3"' not in page
    assert re.search(
        rf'class="number" style="font-size: \d+px; top: \d+px">{re.escape(number)}</div>', page
    )


def test_a_plain_quantity_counts_up_from_zero(tmp_path: Path) -> None:
    page, *_ = build(tmp_path)

    assert re.search(r'countUp\("#number-3", 4000, 0, true, "", [\d.]+\);', page)
    assert '<div id="number-3" class="number"' in page


def test_long_headlines_are_set_smaller_and_on_at_most_two_lines() -> None:
    medium = headline_layout("Electricity without using water")
    assert 96 <= medium.font_px < 132

    short = headline_layout("Blades")
    long = headline_layout("Enormous hydroelectric turbine generators")

    assert short.font_px == 132
    assert short.lines == ["Blades"]
    assert long.font_px < 132
    assert len(long.lines) == 2
    assert all(headline_text_width_px(line, long.font_px) <= 940 for line in long.lines)


@pytest.mark.parametrize(
    "headline", ["Natural History Museum", "Journal Nature", "DNA Leads Back", "WWW MMM WWW"]
)
def test_a_headline_of_wide_letters_stays_inside_the_column(headline: str) -> None:
    # "History Museum" ran off the right edge when every letter counted as half an em (2026-12-17).
    layout = headline_layout(headline)
    assert all(headline_text_width_px(line, layout.font_px) <= 940 for line in layout.lines)


def test_an_accented_letter_is_as_wide_as_its_plain_one() -> None:
    assert headline_text_width_px("\u00f1", 100) == headline_text_width_px("n", 100)


def test_a_headline_starting_lower_case_is_shown_capitalised(tmp_path: Path) -> None:
    lines = [*HYDRO_LINES]
    lines[4] = "The water's motion rushes down a large pipe."
    plan = hydro_plan(pipe={"headline": "water's motion"})

    page, *_ = build(tmp_path, plan=plan, lines=lines)

    assert "Water&#x27;s motion</div>" in page
    assert plan.cards[4].headline == "water's motion"


def test_a_long_headline_is_drawn_smaller_on_the_page(tmp_path: Path) -> None:
    lines = [*HYDRO_LINES]
    lines[4] = "Enormous hydroelectric turbine generators wait below."
    plan = hydro_plan(pipe={"headline": "Enormous hydroelectric turbine generators"})

    page, *_ = build(tmp_path, plan=plan, lines=lines)

    sizes = [int(size) for size in re.findall(r'class="headline" style="font-size: (\d+)px', page)]
    assert sizes[0] == 132
    assert min(sizes) < 132


def test_the_fonts_sounds_photos_and_voice_are_copied(tmp_path: Path) -> None:
    build(tmp_path)
    assets = tmp_path / "project" / "assets"

    assert sorted(path.name for path in (assets / "fonts").iterdir()) == [
        "inter-latin-400-normal.woff2",
        "inter-latin-700-normal.woff2",
        "inter-latin-900-normal.woff2",
        "playfair-display-latin-900-italic.woff2",
    ]
    assert sorted(path.name for path in (assets / "sounds").iterdir()) == [
        "paper.mp3",
        "tick.mp3",
        "whoosh.mp3",
    ]
    assert sorted(path.name for path in (assets / "photos").iterdir()) == [
        "blades.jpg",
        "dam.jpg",
        "lake.jpg",
        "pipe.jpg",
    ]
    assert (assets / "audio.wav").read_bytes() == b"RIFF"
    assert sorted(path.name for path in (tmp_path / "project").iterdir()) == [
        "assets",
        "index.html",
    ]


def test_sounds_play_on_landings_wipes_and_the_fan(tmp_path: Path) -> None:
    page, *_ = build(tmp_path)

    sounds = re.findall(r'src="assets/sounds/(\w+)\.mp3"', page)

    assert sounds.count("paper") == 4 + 1  # four photo cards land, then the fan
    assert sounds.count("whoosh") == 5  # one before each of the five card changes
    assert "tick" not in sounds


def test_text_is_escaped(tmp_path: Path) -> None:
    lines = [*HYDRO_LINES]
    lines[0] = "A dam <b>can</b> make electricity & more."
    plan = hydro_plan(dam={"headline": "<b>can</b> & more", "caption_key_words": ["more"]})
    pictures = photos_for("lake", "pipe", "blades")
    pictures["dam"] = CardPhoto(file="dam.jpg", credit='Photo: "Jo" <script> · CC0')

    page, *_ = build(tmp_path, plan=plan, pictures=pictures, lines=lines)

    assert "<b>" not in page
    assert "&lt;b&gt;can&lt;/b&gt; &amp; more" in page
    assert "&lt;script&gt;" in page


def test_the_only_url_is_the_gsap_that_hyperframes_serves_itself(tmp_path: Path) -> None:
    page, *_ = build(tmp_path)

    assert re.findall(r"https?://[^\s\"')]+", page) == [GSAP_URL]


def test_a_long_pile_hides_older_cards_and_wipes_at_every_change(tmp_path: Path) -> None:
    lines = [f"The dam number {number} holds back water." for number in range(1, 14)]
    cards = [
        make_card(f"photo-{number}", [number], headline="Dam", key=number in (1, 5, 9, 12))
        for number in range(1, 14)
    ]
    cards[3] = make_card("text-4", [4], kind="text", headline="Water", photo_search=None)
    cards[7] = make_card("text-8", [8], kind="text", headline="Water", photo_search=None)
    plan = CardPlan(
        title="DAMS", parts=[[1, 2, 3], [4, 5, 6, 7], [8, 9, 10], [11, 12, 13]], cards=cards
    )
    photo_ids = [card.id for card in cards if card.kind == "photo"]

    page, *_ = build(tmp_path, plan=plan, pictures=photos_for(*photo_ids), lines=lines)

    assert page.count('class="pile-card"') == 11
    # each card is hidden once, when it falls to the fourth place down the pile (7 of 11 do)
    assert len(re.findall(r'tl\.to\("#pile-card-\d+", \{opacity: 0, duration: 0\.3\}', page)) == 7
    assert len(re.findall(r'tl\.fromTo\("#wipe", \{scaleX: 0', page)) == 12
    assert fan_scales(page) == ["0.47"] * 4


def test_a_long_count_keeps_every_digit(tmp_path: Path) -> None:
    lines = [*HYDRO_LINES]
    lines[3] = "Hoover Dam makes 1,234,567 megawatt hours in a busy month."
    plan = hydro_plan(power={"number": "1,234,567", "unit": "megawatt hours"})

    page, *_ = build(tmp_path, plan=plan, lines=lines)

    assert re.search(r'countUp\("#number-3", 1234567, 0, true, "", [\d.]+\);', page)


def test_a_count_up_finishes_before_its_card_ends(tmp_path: Path) -> None:
    lines = [*HYDRO_LINES]
    lines[3] = "At its peak Hoover Dam makes 4,000 megawatts."  # the number is said last but one
    page, _, alignment, total_seconds = build(tmp_path, lines=lines)
    card_end = card_times(hydro_plan(), alignment, total_seconds)[3].end

    count = re.search(r'countUp\("#number-3", 4000, 0, true, "", ([\d.]+)\);', page)

    assert count is not None
    assert float(count.group(1)) + 0.9 <= card_end - 0.4 + 0.01


def test_captions_break_at_a_card_change(tmp_path: Path) -> None:
    page, *_ = build(tmp_path)

    groups = re.findall(r'<div id="caption-group-\d+" class="caption-group"[^>]*>(.*?)</div>', page)
    words_per_group = [re.findall(r">([^<]*)</span>", group) for group in groups]

    # frame 1 ends "the water." and frame 2 starts "So": never in one group
    assert not any("water." in words and "So" in words for words in words_per_group)


def test_cards_left_out_of_the_fan_fade_after_a_text_card(tmp_path: Path) -> None:
    lines = [*HYDRO_LINES, "So why build more dams?"]
    plan = hydro_plan(dam={"key": False})
    plan = plan.model_copy(
        update={
            "parts": [[1, 2], [3, 4], [5, 6, 7]],
            "cards": [
                *plan.cards,
                make_card("why", [7], kind="text", headline="Why more?", photo_search=None),
            ],
        }
    )

    page, *_ = build(tmp_path, plan=plan, lines=lines)

    assert re.search(r'tl\.to\("#pile-card-0", \{opacity: 0, duration: 0\.4\}', page)
    assert fan_scales(page) == ["0.36"] * 3


# --- arrows ----------------------------------------------------------------------------------

BLADES_CARD = 5  # the blades card's place in the hydro plan


def arrow_plan(draw_word: str | None = "blades") -> CardPlan:
    return hydro_plan(blades={"arrow_part": "blades", "arrow_draw_word": draw_word})


def blades_card_start(page: str) -> float:
    return float(attribute(scene_tags(page)[BLADES_CARD], "data-start"))


def word_start(alignment: WordAlignment, frame_number: int, text: str) -> float:
    return next(
        word.start
        for word in alignment.words
        if word.frame_number == frame_number and word.text.strip(".,") == text
    )


def timeline_second(page: str, selector: str) -> float:
    found = re.search(rf'tl\.fromTo\("{re.escape(selector)}",.*?, ([\d.]+)\);', page)
    assert found is not None, f"{selector} isn't animated"
    return float(found.group(1))


def tick_seconds(page: str) -> list[float]:
    return [
        float(second)
        for second in re.findall(
            r'src="assets/sounds/tick\.mp3" data-start="([\d.]+)" data-duration="0.2"[^>]*'
            r'data-volume="0.45"',
            page,
        )
    ]


def test_an_arrow_is_drawn_on_its_card_with_a_shaft_a_head_and_a_shadow(tmp_path: Path) -> None:
    page, *_ = build(tmp_path, plan=arrow_plan(), arrow_tips={"blades": ArrowTip(x=700, y=380)})

    card = re.search(rf'<div id="pile-card-{BLADES_CARD}".*?</svg></div>', page)
    assert card is not None, "the arrow sits on the blades card"
    markup = card.group(0)
    assert f'viewBox="0 0 {CARD_WIDTH_PX} {CARD_HEIGHT_PX}"' in markup
    assert f'id="arrow-shaft-{BLADES_CARD}" class="arrow-line"' in markup
    assert 'pathLength="1"' in markup
    assert f'id="arrow-head-{BLADES_CARD}" class="arrow-line"' in markup
    assert 'class="arrow-shadow"' in markup
    # The arrow sits beside the photo, not inside it, so the push-in doesn't move it.
    assert markup.index('<div class="photo">') < markup.index("<svg")
    assert page.count("<svg") == 1


def test_the_arrow_draws_when_its_word_is_said_and_the_head_ticks(tmp_path: Path) -> None:
    page, _, alignment, _ = build(
        tmp_path, plan=arrow_plan(), arrow_tips={"blades": ArrowTip(x=700, y=380)}
    )

    said = word_start(alignment, 6, "blades")
    assert timeline_second(page, f"#arrow-shaft-{BLADES_CARD}") == pytest.approx(said, abs=0.01)
    assert "strokeDashoffset: 1" in page and "strokeDashoffset: 0" in page
    assert timeline_second(page, f"#arrow-head-{BLADES_CARD}") == pytest.approx(
        said + 0.5, abs=0.01
    )
    assert tick_seconds(page) == [pytest.approx(said + 0.5, abs=0.01)]


def test_without_its_word_the_arrow_draws_just_after_the_card_lands(tmp_path: Path) -> None:
    page, *_ = build(
        tmp_path, plan=arrow_plan(draw_word=None), arrow_tips={"blades": ArrowTip(x=700, y=380)}
    )

    start = blades_card_start(page)
    assert timeline_second(page, f"#arrow-shaft-{BLADES_CARD}") == pytest.approx(start + 0.6)
    assert tick_seconds(page) == [pytest.approx(start + 1.1)]


def test_an_arrow_word_said_as_the_card_lands_waits_for_the_card(tmp_path: Path) -> None:
    page, *_ = build(
        tmp_path, plan=arrow_plan(draw_word="it"), arrow_tips={"blades": ArrowTip(x=700, y=380)}
    )

    start = blades_card_start(page)
    assert timeline_second(page, f"#arrow-shaft-{BLADES_CARD}") == pytest.approx(start + 0.5)


def test_an_arrow_word_said_late_still_finishes_before_the_card_ends(tmp_path: Path) -> None:
    page, _, _, total_seconds = build(
        tmp_path, plan=arrow_plan(draw_word="wheel"), arrow_tips={"blades": ArrowTip(x=700, y=380)}
    )

    head_second = timeline_second(page, f"#arrow-head-{BLADES_CARD}")
    assert head_second + 0.2 <= total_seconds  # the blades card ends with the voice


def test_the_photo_pushes_in_toward_the_arrow_tip(tmp_path: Path) -> None:
    page, *_ = build(tmp_path, plan=arrow_plan(), arrow_tips={"blades": ArrowTip(x=690, y=480)})

    blades = re.search(
        rf'#pile-card-{BLADES_CARD} \.photo > \*", \{{[^}}]*transformOrigin: "([^"]+)"', page
    )
    dam = re.search(r'#pile-card-0 \.photo > \*", \{[^}]*transformOrigin: "([^"]+)"', page)
    assert blades is not None and dam is not None
    assert blades.group(1) == "75% 75%"
    assert dam.group(1) == "50% 50%"  # a card without an arrow pushes in to its centre


def test_no_arrow_tip_means_no_arrow_and_no_tick(tmp_path: Path) -> None:
    page, *_ = build(tmp_path, plan=arrow_plan(), arrow_tips={})

    assert "<svg" not in page
    assert tick_seconds(page) == []


def test_a_tip_for_a_card_shown_as_text_draws_nothing(tmp_path: Path) -> None:
    pictures = photos_for("dam", "lake", "pipe")
    pictures["blades"] = None
    page, *_ = build(
        tmp_path,
        plan=arrow_plan(),
        pictures=pictures,
        arrow_tips={"blades": ArrowTip(x=700, y=380)},
    )

    assert "<svg" not in page


def _inside_card(x: float, y: float, margin: float) -> bool:
    return margin <= x <= CARD_WIDTH_PX - margin and margin <= y <= CARD_HEIGHT_PX - margin


@pytest.mark.parametrize("tip_x", [40, 120, 300, 460, 620, 800, 880])
@pytest.mark.parametrize("tip_y", [40, 160, 320, 480, 600])
def test_the_arrow_comes_in_from_the_roomier_side_and_stays_inside_the_card(
    tip_x: int, tip_y: int
) -> None:
    shape = arrow_shape(ArrowTip(x=tip_x, y=tip_y))

    tail_x, tail_y = shape.tail
    assert ((tail_x - tip_x) ** 2 + (tail_y - tip_y) ** 2) ** 0.5 == pytest.approx(280, abs=1)
    assert _inside_card(tail_x, tail_y, margin=20)
    assert _inside_card(*shape.bend, margin=0)
    for barb in shape.head_barbs:
        assert _inside_card(*barb, margin=0)
    # From the side with more room: the tail is on the far side of the card's middle.
    assert (tail_x > tip_x) == (tip_x <= CARD_WIDTH_PX / 2)
    assert (tail_y > tip_y) == (tip_y <= CARD_HEIGHT_PX / 2)


# --- AI clips ---------------------------------------------------------------------------------


def with_clip(card_id: str, seconds: float) -> dict[str, CardPhoto | None]:
    pictures = photos_for("dam", "lake", "pipe", "blades")
    pictures[card_id] = CardPhoto(
        file=f"{card_id}.jpg", credit="AI video", clip_file=f"{card_id}.mp4", clip_seconds=seconds
    )
    return pictures


def clip_tag(page: str) -> str:
    found = re.search(r"<video [^>]*>", page)
    assert found is not None
    return found.group(0)


def lake_scene_tag(page: str, clip: str) -> str:
    """The card scene the clip belongs to (same number as its ``pile-clip-N`` id)."""
    number = attribute(clip, "id").removeprefix("pile-clip-")
    return next(t for t in scene_tags(page) if f'id="scene-{number}"' in t)


def test_a_card_with_a_clip_plays_it_over_its_still_from_the_card_start(tmp_path: Path) -> None:
    page, *_ = build(tmp_path, pictures=with_clip("lake", 8.0))
    tag = clip_tag(page)
    assert 'src="assets/clips/lake.mp4"' in tag and "muted" in tag
    assert 'class="clip"' in tag
    card_tag = lake_scene_tag(page, tag)
    assert attribute(tag, "data-start") == attribute(card_tag, "data-start")
    # The clip is in the pile card, over its still, which stays once the clip has played.
    assert re.search(r'<img src="assets/photos/lake.jpg" alt=""/><video ', page)
    assert (tmp_path / "project" / "assets" / "clips" / "lake.mp4").exists()


def test_a_first_clip_shown_early_plays_from_the_videos_start(tmp_path: Path) -> None:
    pictures = with_clip("lake", 6.0)
    pictures["dam"] = None

    page, *_ = build(tmp_path, pictures=pictures)

    assert attribute(clip_tag(page), "data-start") == "0.00"


def test_a_long_clip_stops_when_its_card_ends(tmp_path: Path) -> None:
    page, *_ = build(tmp_path, pictures=with_clip("lake", 8.0))
    tag = clip_tag(page)
    card_tag = lake_scene_tag(page, tag)
    assert float(attribute(tag, "data-duration")) <= float(attribute(card_tag, "data-duration"))
    assert attribute(tag, "data-playback-rate") == "1.00"


def test_a_short_clip_plays_a_little_slower_but_never_below_the_slowest_rate(
    tmp_path: Path,
) -> None:
    page, *_ = build(tmp_path, pictures=with_clip("lake", 0.5))
    assert attribute(clip_tag(page), "data-playback-rate") == "0.80"
    assert attribute(clip_tag(page), "data-duration") == "0.62"


def test_the_pile_is_untimed_so_the_clip_can_time_itself(tmp_path: Path) -> None:
    page, *_ = build(tmp_path, pictures=with_clip("lake", 4.0))
    stack = re.search(r'<div id="stack"[^>]*>', page)
    assert stack is not None and "data-start" not in stack.group(0)


# --- animated diagrams ------------------------------------------------------------------------


def test_a_diagram_covers_the_pile_while_its_card_lasts(tmp_path: Path) -> None:
    falling = DiagramDrawing(
        problems=[],
        one_idea="Water speeds up.",
        steps=[],
        svg='<circle id="drop" r="20"/>',
        timeline='show("drop", 0.5);',
    )
    pictures = photos_for("dam", "lake", "blades")
    page, _, alignment, total_seconds = build(
        tmp_path, pictures={**pictures, "pipe": None}, diagrams={"pipe": falling}
    )
    start = card_times(hydro_plan(), alignment, total_seconds)[4].start
    scene = re.search(r'<div id="diagram-4-scene"[^>]*>', page)
    assert scene is not None
    assert float(attribute(scene.group(0), "data-start")) == pytest.approx(start, abs=0.011)
    assert '<circle id="drop" r="20"/>' in page
    motion = json.dumps('show("drop", 0.5);')
    assert f'drawDiagram("diagram-4", {start:.2f}, {motion});' in page
    assert "A large pipe" not in page  # no headline: the diagram has its own labels
    assert "pile-card-4" not in page
