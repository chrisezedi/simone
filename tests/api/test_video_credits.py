"""A video's credits as plain lines for the panel, from either stored shape (no database)."""

from core.api.video_credits import CreditLineOut, credit_lines

COMMONS_PAGE = "https://commons.wikimedia.org/wiki/File:Ada_Lovelace.jpg"
CC_BY = "https://creativecommons.org/licenses/by/4.0"


def test_an_old_3d_videos_credits_become_lines_with_links() -> None:
    stored: list[object] = [
        {"kind": "ai_picture", "subject": "Lion", "version": "1", "model": "Seedream 5.5"},
        {
            "kind": "commons_photo",
            "subject": "Ada Lovelace",
            "title": "Ada Lovelace portrait",
            "creator": "Alfred Chalon",
            "licence": "CC BY 4.0",
            "licence_url": CC_BY,
            "source_page": COMMONS_PAGE,
        },
        {"kind": "voice", "text": "AI narration (Qwen3 TTS)"},
        {"kind": "music", "text": "Music: “Easy Lemon” by Kevin MacLeod (CC BY 4.0)"},
    ]
    assert credit_lines("3d", stored) == [
        CreditLineOut(text="Lion: AI picture (Seedream 5.5)", source_url=None, licence_url=None),
        CreditLineOut(
            text="Ada Lovelace: “Ada Lovelace portrait” by Alfred Chalon, CC BY 4.0",
            source_url=COMMONS_PAGE,
            licence_url=CC_BY,
        ),
        CreditLineOut(text="AI narration (Qwen3 TTS)", source_url=None, licence_url=None),
        CreditLineOut(
            text="Music: “Easy Lemon” by Kevin MacLeod (CC BY 4.0)",
            source_url=None,
            licence_url=None,
        ),
    ]


def test_an_old_photo_videos_credits_name_each_frame() -> None:
    stored: list[object] = [
        {"kind": "ai", "frame": 1, "ai_model": "google/gemini-nano-banana-2.1", "title": None},
        {
            "kind": "photo",
            "frame": 2,
            "title": "nomadic male lion rests shade",
            "creator": None,
            "license": "CC0 1.0",
            "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
            "source_page": "https://www.rawpixel.com/image/8811905",
        },
    ]
    assert credit_lines("photo", stored) == [
        CreditLineOut(
            text="Frame 1: AI picture (google/gemini-nano-banana-2.1)",
            source_url=None,
            licence_url=None,
        ),
        CreditLineOut(
            text="Frame 2: “nomadic male lion rests shade”, CC0 1.0",
            source_url="https://www.rawpixel.com/image/8811905",
            licence_url="https://creativecommons.org/publicdomain/zero/1.0/",
        ),
    ]


def test_entries_it_cant_read_are_left_out() -> None:
    stored: list[object] = [
        "a bare string",
        {"kind": "hologram", "text": "?"},
        {"kind": "voice"},  # no text
        {"kind": "ai_picture", "subject": 7},
        {"kind": "voice", "text": "AI narration (Qwen3 TTS)"},
    ]
    assert [line.text for line in credit_lines("3d", stored)] == ["AI narration (Qwen3 TTS)"]
    assert credit_lines("3d", None) == []


def test_a_link_that_isnt_http_is_dropped() -> None:
    stored: list[object] = [
        {
            "kind": "commons_photo",
            "subject": "Ada",
            "title": "Ada",
            "creator": None,
            "licence": None,
            "licence_url": "javascript:alert(1)",
            "source_page": "file:///etc/passwd",
        }
    ]
    assert credit_lines("3d", stored) == [
        CreditLineOut(text="Ada: “Ada”", source_url=None, licence_url=None)
    ]


def test_a_credit_with_media_reads_as_the_same_line_as_one_without() -> None:
    without_media: dict[str, str | None] = {
        "kind": "commons_photo",
        "subject": "Ada Lovelace",
        "title": "Ada Lovelace portrait",
        "creator": "Alfred Chalon",
        "licence": "CC BY 4.0",
        "licence_url": CC_BY,
        "source_page": COMMONS_PAGE,
    }
    stored: list[object] = [
        without_media,
        {**without_media, "media": "photo"},
        {**without_media, "media": "video"},
    ]
    lines = credit_lines("editorial", stored)
    assert len(lines) == 3
    assert lines[1] == lines[0] and lines[2] == lines[0]
