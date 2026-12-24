"""An editorial-stack video's credits: the credits file names every shown photo in full with its
links and the voice, never music; the board's data uses the 3D entry shapes."""

from agents.video.cards.card_credits import card_credit_entries, card_credits_text
from agents.video.cards.card_pictures import CardPicture, card_credit_line
from agents.video.cards.card_plan import CardPlan
from agents.video.named_thing_photos import CommonsCandidate, commons_photo_credit
from agents.video.photo_credit import PhotoCredit
from core.api.video_credits import credit_lines
from tests.video.cards.test_card_plan import make_card
from tests.video.cards.test_photo_picking import commons_photo

LONG_CREATOR = "The Bureau of Reclamation Lower Colorado Region Photography Archive Team"
PLAN = CardPlan(
    title="HYDRO DAMS",
    parts=[[1], [2], [3]],
    cards=[
        make_card("station", [1], headline="Power station", photo_search="dam"),
        make_card("why", [2], kind="text", headline="Why build more?"),
        make_card("pipe", [3], headline="Steep pipe", photo_search="pipe"),
    ],
)


def shown_photo(card_id: str, number: int, place_label: str, **changes: object) -> CardPicture:
    credit = commons_photo_credit(CommonsCandidate(commons_photo(number, **changes), qid=None))
    return CardPicture(
        card_id=card_id,
        file=f"{card_id}.jpg",
        credit_line=card_credit_line(credit, place_label),
        place_label=place_label,
        note=None,
        credit=credit,
    )


def text_card(card_id: str) -> CardPicture:
    return CardPicture(
        card_id=card_id,
        file=None,
        credit_line=None,
        place_label="",
        note="No fitting free photo of pipe; shown with another card's photo",
        credit=None,
    )


def test_the_credits_file_names_each_photo_with_its_links_and_the_voice() -> None:
    pictures = [shown_photo("station", 1, "Hoover Dam, Nevada"), text_card("pipe")]
    assert card_credits_text("Dams", PLAN, pictures, voice_name="Qwen3 TTS") == (
        'Credits for "Dams"\n'
        "\n"
        "Hoover Dam, Nevada · Photo: Jane Smith · CC BY 4.0 "
        "(page: https://commons.wikimedia.org/wiki/File:Dam_1.jpg; "
        "licence: https://creativecommons.org/licenses/by/4.0)\n"
        "\n"
        "Photos from Wikimedia Commons.\n"
        "Voice: AI narration (Qwen3 TTS).\n"
    )


def test_a_long_creator_is_written_in_full_in_the_credits_file() -> None:
    picture = shown_photo("station", 1, "", artist=LONG_CREATOR)
    assert picture.credit_line is not None and "…" in picture.credit_line  # the card's line
    text = card_credits_text("Dams", PLAN, [picture], voice_name="Qwen3 TTS")
    assert f"Photo: {LONG_CREATOR} · CC BY 4.0" in text


def test_a_video_with_no_photos_credits_only_the_voice() -> None:
    assert card_credits_text("Dams", PLAN, [text_card("station")], voice_name="Qwen3 TTS") == (
        'Credits for "Dams"\n\nVoice: AI narration (Qwen3 TTS).\n'
    )
    assert card_credit_entries(PLAN, [text_card("station")], voice_name="Qwen3 TTS") == [
        {"kind": "voice", "text": "AI narration (Qwen3 TTS)"}
    ]


def test_the_board_data_names_each_photo_by_its_cards_headline() -> None:
    pictures = [shown_photo("station", 1, ""), shown_photo("pipe", 2, "")]
    entries = card_credit_entries(PLAN, pictures, voice_name="Qwen3 TTS")
    assert [entry.get("subject") for entry in entries] == ["Power station", "Steep pipe", None]
    assert entries[1]["source_page"] == "https://commons.wikimedia.org/wiki/File:Dam_2.jpg"
    assert "music" not in [entry["kind"] for entry in entries]


def test_the_board_names_a_stand_in_photo_by_what_it_really_shows() -> None:
    stand_in = shown_photo("pipe", 1, "Lake Mead, Nevada").model_copy(update={"stand_in": True})
    [entry, _] = card_credit_entries(PLAN, [stand_in], voice_name="Sarah")
    assert entry["subject"] == "Lake Mead, Nevada"


def ai_image(card_id: str) -> CardPicture:
    return CardPicture(
        card_id=card_id,
        file=f"{card_id}.png",
        credit_line="AI image",
        place_label="",
        note=None,
        credit=None,
        ai_model="bytedance-seed/seedream-5-5",
    )


def test_an_ai_image_is_credited_with_its_model_in_the_credits_file() -> None:
    pictures = [shown_photo("station", 1, ""), ai_image("pipe")]
    text = card_credits_text("Dams", PLAN, pictures, voice_name="Qwen3 TTS")
    assert text == (
        'Credits for "Dams"\n'
        "\n"
        "Photo: Jane Smith · CC BY 4.0 "
        "(page: https://commons.wikimedia.org/wiki/File:Dam_1.jpg; "
        "licence: https://creativecommons.org/licenses/by/4.0)\n"
        "Steep pipe · AI image (Seedream 5.5)\n"
        "\n"
        "Photos from Wikimedia Commons.\n"
        "Voice: AI narration (Qwen3 TTS).\n"
    )


def test_a_video_with_only_ai_images_has_no_wikimedia_line() -> None:
    text = card_credits_text("Dams", PLAN, [ai_image("pipe")], voice_name="Qwen3 TTS")
    assert text == (
        'Credits for "Dams"\n\nSteep pipe · AI image (Seedream 5.5)\n\n'
        "Voice: AI narration (Qwen3 TTS).\n"
    )


def test_the_board_reads_an_ai_image_as_an_ai_picture() -> None:
    entries = card_credit_entries(
        PLAN, [shown_photo("station", 1, ""), ai_image("pipe")], voice_name="Qwen3 TTS"
    )
    assert entries[1] == {
        "kind": "ai_picture",
        "subject": "Steep pipe",
        "version": None,
        "model": "Seedream 5.5",
    }
    lines = credit_lines("editorial", list(entries))
    assert lines[1].text == "Steep pipe: AI picture (Seedream 5.5)"


def ai_clip(card_id: str) -> CardPicture:
    return ai_image(card_id).model_copy(
        update={
            "file": f"{card_id}.jpg",
            "credit_line": "AI video",
            "ai_model": "google/veo-3.1-lite",
            "clip_file": f"{card_id}.mp4",
            "clip_seconds": 4.0,
        }
    )


def test_an_ai_clip_is_credited_as_ai_video_with_its_model() -> None:
    text = card_credits_text("Dams", PLAN, [ai_clip("pipe")], voice_name="Qwen3 TTS")
    assert "Steep pipe · AI video (Veo 3.1 Lite)\n" in text
    entries = card_credit_entries(PLAN, [ai_clip("pipe")], voice_name="Qwen3 TTS")
    assert entries[0]["kind"] == "ai_picture" and entries[0]["model"] == "Veo 3.1 Lite"


def pexels_clip(card_id: str) -> CardPicture:
    credit = PhotoCredit(
        title="a cat on a sofa",
        creator="Jane Doe",
        creator_url=None,
        license="Pexels License",
        license_version=None,
        license_url="https://www.pexels.com/license/",
        source_page="https://www.pexels.com/video/a-cat-on-a-sofa-7/",
        source="pexels",
    )
    return ai_image(card_id).model_copy(
        update={"credit": credit, "ai_model": None, "clip_file": f"{card_id}.mp4"}
    )


def test_a_pexels_clip_credits_its_creator_and_links_to_pexels() -> None:
    text = card_credits_text("Dams", PLAN, [pexels_clip("pipe")], voice_name="Qwen3 TTS")
    assert "Video: Jane Doe · Pexels License (page: https://www.pexels.com/video/" in text
    assert "Videos provided by Pexels (https://www.pexels.com)." in text
    assert "Wikimedia" not in text


def test_a_commons_clip_is_credited_as_a_video() -> None:
    clip = shown_photo("pipe", 1, "").model_copy(update={"clip_file": "pipe.mp4"})
    text = card_credits_text("Dams", PLAN, [clip], voice_name="Qwen3 TTS")
    assert "Video: Jane Smith · CC BY 4.0" in text
    assert "Photos and videos from Wikimedia Commons." in text


def test_a_stored_photo_credit_says_media_photo() -> None:
    entries = card_credit_entries(PLAN, [shown_photo("pipe", 1, "")], voice_name="Qwen3 TTS")
    assert entries[0]["kind"] == "commons_photo" and entries[0]["media"] == "photo"


def test_a_stored_clip_credit_says_media_video() -> None:
    clip = shown_photo("pipe", 1, "").model_copy(update={"clip_file": "pipe.mp4"})
    entries = card_credit_entries(PLAN, [clip], voice_name="Qwen3 TTS")
    assert entries[0]["kind"] == "commons_photo" and entries[0]["media"] == "video"


def test_a_pexels_clip_credit_says_media_video() -> None:
    entries = card_credit_entries(PLAN, [pexels_clip("pipe")], voice_name="Qwen3 TTS")
    assert entries[0]["kind"] == "commons_photo" and entries[0]["media"] == "video"
