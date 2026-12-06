"""``credits.txt`` and the credits stored on the video (ADR 0036)."""

from simone.video.credits_text import credits_as_data, write_credits_text
from simone.video.frame_pictures import FramePicture, PhotoCredit

FLICKR_CREDIT = PhotoCredit(
    title="Cat on a table",
    creator="Lisa Zins",
    creator_url="https://www.flickr.com/photos/lisa",
    license="by",
    license_version="2.0",
    license_url="https://creativecommons.org/licenses/by/2.0/",
    source_page="https://www.flickr.com/photos/94846844@N04/33454939148",
    openverse_id="0fe6",
)


def photo(frame_number: int, credit: PhotoCredit = FLICKR_CREDIT) -> FramePicture:
    return FramePicture(
        frame_number=frame_number,
        file_name=f"frame-{frame_number:02d}.jpg",
        kind="photo",
        focal_x=0.5,
        focal_y=0.4,
        credit=credit,
        ai_model=None,
        search_phrases=["cat table"],
    )


COMMONS_CREDIT = PhotoCredit(
    title="Jensen Huang at the U.S. Leadership in AI discussion",
    creator="Stanford Graduate School of Business",
    creator_url=None,
    license="CC BY 4.0",
    license_version=None,
    license_url="https://creativecommons.org/licenses/by/4.0",
    source_page="https://commons.wikimedia.org/wiki/File:Jensen_Huang.jpg",
    source="wikimedia",
    commons_file="File:Jensen Huang.jpg",
    wikidata_qid="Q305177",
)


def reused(frame_number: int, from_frame: int, credit: PhotoCredit) -> FramePicture:
    return photo(frame_number, credit).model_copy(
        update={"kind": "reused", "reused_from_frame": from_frame}
    )


def ai_picture(frame_number: int) -> FramePicture:
    return FramePicture(
        frame_number=frame_number,
        file_name=f"frame-{frame_number:02d}.jpg",
        kind="ai",
        focal_x=0.5,
        focal_y=0.5,
        credit=None,
        ai_model="google/gemini-nano-banana-2.1",
        search_phrases=["glass falling"],
    )


def test_the_credits_text_names_every_frame_openverse_and_the_voice() -> None:
    public_domain = FLICKR_CREDIT.model_copy(
        update={
            "title": None,
            "creator": None,
            "license": "pdm",
            "license_version": "1.0",
            "license_url": None,
        }
    )
    closest = photo(3).model_copy(update={"kind": "closest_photo"})
    text = write_credits_text(
        "Why cats knock glasses over",
        [photo(1), ai_picture(2), closest, photo(4, public_domain)],
        voice_name="Qwen Audio 3.1 TTS Plus",
    )
    assert text == (
        'Credits for "Why cats knock glasses over"\n'
        "\n"
        'Frame 1: "Cat on a table" by Lisa Zins, CC BY 2.0 '
        "(https://creativecommons.org/licenses/by/2.0/). "
        "Source: https://www.flickr.com/photos/94846844@N04/33454939148. "
        "Cropped and zoomed, with motion.\n"
        "Frame 2: AI-generated image (google/gemini-nano-banana-2.1).\n"
        'Frame 3: "Cat on a table" by Lisa Zins, CC BY 2.0 '
        "(https://creativecommons.org/licenses/by/2.0/). "
        "Source: https://www.flickr.com/photos/94846844@N04/33454939148. "
        "Cropped and zoomed, with motion.\n"
        'Frame 4: "Untitled" by an unknown creator, Public Domain Mark 1.0. '
        "Source: https://www.flickr.com/photos/94846844@N04/33454939148. "
        "Cropped and zoomed, with motion.\n"
        "\n"
        "Photos found via Openverse; this video is not endorsed or certified by Openverse.\n"
        "Voice: AI narration (Qwen Audio 3.1 TTS Plus).\n"
    )


def test_a_video_of_only_ai_pictures_doesnt_mention_openverse() -> None:
    text = write_credits_text("t", [ai_picture(1)], voice_name="Qwen")
    assert "Openverse" not in text


def test_cc0_is_named_plainly() -> None:
    cc0 = FLICKR_CREDIT.model_copy(update={"license": "cc0", "license_version": "1.0"})
    assert "CC0 1.0" in write_credits_text("t", [photo(1, cc0)], voice_name="Qwen")


def test_the_credits_are_stored_as_one_entry_per_frame() -> None:
    assert credits_as_data([photo(1), ai_picture(2)]) == [
        {
            "frame": 1,
            "kind": "photo",
            "title": "Cat on a table",
            "creator": "Lisa Zins",
            "creator_url": "https://www.flickr.com/photos/lisa",
            "license": "CC BY 2.0",
            "license_url": "https://creativecommons.org/licenses/by/2.0/",
            "source_page": "https://www.flickr.com/photos/94846844@N04/33454939148",
            "ai_model": None,
            "source": "openverse",
            "wikidata_qid": None,
            "reused_from_frame": None,
        },
        {
            "frame": 2,
            "kind": "ai",
            "title": None,
            "creator": None,
            "creator_url": None,
            "license": None,
            "license_url": None,
            "source_page": None,
            "ai_model": "google/gemini-nano-banana-2.1",
            "source": None,
            "wikidata_qid": None,
            "reused_from_frame": None,
        },
    ]


def test_a_commons_photo_is_credited_with_its_licence_name_and_file_page() -> None:
    text = write_credits_text(
        "Nvidia",
        [photo(1, COMMONS_CREDIT), reused(2, 1, COMMONS_CREDIT)],
        voice_name="Qwen",
    )
    assert (
        'Frame 1: "Jensen Huang at the U.S. Leadership in AI discussion" by Stanford Graduate '
        "School of Business, CC BY 4.0 (https://creativecommons.org/licenses/by/4.0). "
        "Source: Wikimedia Commons, https://commons.wikimedia.org/wiki/File:Jensen_Huang.jpg. "
        "Cropped and zoomed, with motion.\n"
    ) in text
    assert "Frame 2: the same picture as frame 1.\n" in text
    assert "Photos from Wikimedia Commons.\n" in text
    assert "Openverse" not in text  # no Openverse photo was used


def test_both_sources_get_their_lines() -> None:
    text = write_credits_text("t", [photo(1, COMMONS_CREDIT), photo(2)], voice_name="Qwen")
    assert "Photos from Wikimedia Commons." in text
    assert "Photos found via Openverse" in text


def test_a_commons_photo_is_stored_with_its_source_and_qid() -> None:
    [entry] = credits_as_data([photo(1, COMMONS_CREDIT)])
    assert isinstance(entry, dict)
    assert (entry["source"], entry["wikidata_qid"], entry["license"]) == (
        "wikimedia",
        "Q305177",
        "CC BY 4.0",
    )


def test_a_credit_saved_before_sources_existed_reads_as_openverse() -> None:
    old = {k: v for k, v in FLICKR_CREDIT.model_dump().items() if k not in {"source"}}
    credit = PhotoCredit.model_validate(old)
    assert (credit.source, credit.photo_key) == ("openverse", "0fe6")
    assert COMMONS_CREDIT.photo_key == "File:Jensen Huang.jpg"


MUSIC_CREDIT = (
    '"Windswept" Kevin MacLeod (incompetech.com) Licensed under Creative Commons: '
    "By Attribution 4.0 License http://creativecommons.org/licenses/by/4.0/"
)


def test_the_music_is_credited_with_incompetechs_line_after_the_voice() -> None:
    text = write_credits_text("t", [ai_picture(1)], voice_name="Qwen", music_credit=MUSIC_CREDIT)
    assert text.endswith(f"Voice: AI narration (Qwen).\nMusic: {MUSIC_CREDIT}\n")


def test_no_music_no_music_line() -> None:
    assert "Music" not in write_credits_text("t", [ai_picture(1)], voice_name="Qwen")
