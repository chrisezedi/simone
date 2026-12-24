"""The credits line and the AI flag, worked out from a video's stored credit entries."""

from collections.abc import Mapping

from agents.publisher.credits_line import summarise_credits

BY_4_URL = "https://creativecommons.org/licenses/by/4.0/"
BY_2_URL = "https://creativecommons.org/licenses/by/2.0/"
BY_SA_3_URL = "https://creativecommons.org/licenses/by-sa/3.0/"


def photo(
    licence: str | None,
    *,
    licence_url: str | None = None,
    source_page: str | None = "https://commons.wikimedia.org/wiki/File:A.jpg",
    media: str | None = "photo",
    creator: str | None = "Someone",
) -> dict[str, str | None]:
    return {
        "kind": "commons_photo",
        "media": media,
        "subject": "A card",
        "title": "A",
        "creator": creator,
        "licence": licence,
        "licence_url": licence_url,
        "source_page": source_page,
    }


VOICE = {"kind": "voice", "text": "AI narration (Someone)"}
AI_IMAGE = {"kind": "ai_picture", "subject": "A card", "version": None, "model": "Seedream 5.5"}


def test_no_entries_means_no_line_and_no_ai_content() -> None:
    summary = summarise_credits([])
    assert summary.credits_line is None
    assert summary.has_ai_content is False


def test_a_cc_by_photo_gives_the_spec_wording_with_its_licence_link() -> None:
    summary = summarise_credits([photo("CC BY 4.0", licence_url=BY_4_URL), VOICE])
    assert summary.credits_line == f"Photos edited, credited on screen. Licences: {BY_4_URL}"


def test_each_licence_link_is_given_once_whatever_its_scheme_or_trailing_slash() -> None:
    entries = [
        photo("CC BY 4.0", licence_url="https://creativecommons.org/licenses/by/4.0/"),
        photo("CC BY 4.0", licence_url="http://creativecommons.org/licenses/by/4.0"),
        photo("CC BY 4.0", licence_url="https://creativecommons.org/licenses/by/4.0"),
    ]
    summary = summarise_credits(entries)
    assert summary.credits_line == (
        "Photos edited, credited on screen. Licences: https://creativecommons.org/licenses/by/4.0/"
    )


def test_two_cc_by_versions_give_two_links_in_order() -> None:
    entries = [
        photo("CC BY 4.0", licence_url=BY_4_URL),
        photo("CC BY 2.0", licence_url=BY_2_URL),
    ]
    summary = summarise_credits(entries)
    assert summary.credits_line == (
        f"Photos edited, credited on screen. Licences: {BY_4_URL}, {BY_2_URL}"
    )


def test_the_word_matches_what_was_used() -> None:
    videos = summarise_credits([photo("CC BY 4.0", licence_url=BY_4_URL, media="video")])
    mixed = summarise_credits(
        [
            photo("CC BY 4.0", licence_url=BY_4_URL, media="video"),
            photo("CC BY 2.0", licence_url=BY_2_URL),
        ]
    )
    assert videos.credits_line is not None
    assert videos.credits_line.startswith("Videos edited, credited on screen.")
    assert mixed.credits_line is not None
    assert mixed.credits_line.startswith("Photos and videos edited, credited on screen.")


def test_an_entry_without_the_photo_or_video_label_counts_as_a_photo() -> None:
    summary = summarise_credits([photo("CC BY 4.0", licence_url=BY_4_URL, media=None)])
    assert summary.credits_line is not None
    assert summary.credits_line.startswith("Photos edited,")


def test_only_the_cc_by_pictures_decide_the_word() -> None:
    entries = [
        photo("CC0 1.0", media="photo"),
        photo("CC BY 4.0", licence_url=BY_4_URL, media="video"),
    ]
    summary = summarise_credits(entries)
    assert summary.credits_line is not None
    assert summary.credits_line.startswith("Videos edited,")


def test_cc0_public_domain_and_pexels_need_no_line() -> None:
    entries = [
        photo("CC0 1.0", licence_url="https://creativecommons.org/publicdomain/zero/1.0/"),
        photo("Public Domain Mark"),
        photo("Public domain"),
        photo("Pexels License", licence_url="https://www.pexels.com/license/"),
    ]
    assert summarise_credits(entries).credits_line is None


def test_a_licence_named_pd_or_pdm_needs_no_line() -> None:
    entries = [photo("PD"), photo("PDM"), photo(" pdm "), photo("PD-US")]
    assert summarise_credits(entries).credits_line is None


def test_a_licence_that_only_contains_the_letters_pd_or_pdm_is_still_credited() -> None:
    for licence in ("Spdm Open Licence", "XPD", "pdq 1.0", "Updated terms", "Pdmx"):
        assert summarise_credits([photo(licence)]).credits_line is not None, licence


def test_a_cc_by_photo_without_a_licence_link_is_covered_by_its_commons_page() -> None:
    page = "https://commons.wikimedia.org/wiki/File:Lion.jpg"
    summary = summarise_credits([photo("CC BY 4.0", licence_url=None, source_page=page)])
    assert summary.credits_line == f"Photos edited, credited on screen. Licences: {page}"


def test_a_cc_by_photo_with_no_link_at_all_still_gets_the_line_without_links() -> None:
    summary = summarise_credits([photo("CC BY 4.0", licence_url=None, source_page=None)])
    assert summary.credits_line == "Photos edited, credited on screen."


def test_a_share_alike_photo_names_its_maker_and_shares_the_video_the_same_way() -> None:
    entries = [
        photo("CC BY-SA 3.0", licence_url=BY_SA_3_URL, creator="Ana Silva"),
        photo("CC BY-SA 3.0", licence_url=BY_SA_3_URL, creator="Ben Okoro"),
        photo("CC BY-SA 3.0", licence_url=BY_SA_3_URL, creator="Ana Silva"),
    ]
    assert summarise_credits(entries).credits_line == (
        f"Photos edited, credited on screen. Licences: {BY_SA_3_URL}\n"
        "Includes CC BY-SA work by Ana Silva, Ben Okoro, so this video may be shared under "
        "CC BY-SA 4.0: https://creativecommons.org/licenses/by-sa/4.0/"
    )


def test_sharing_the_video_leaves_out_pexels_clips() -> None:
    entries = [
        photo("CC BY-SA 3.0", licence_url=BY_SA_3_URL, creator="Ana Silva"),
        photo("Pexels License", media="video"),
    ]
    line = summarise_credits(entries).credits_line
    assert line is not None
    assert "so this video (except its Pexels clips) may be shared under CC BY-SA 4.0" in line


def test_a_share_alike_photo_with_no_named_maker_is_credited_to_wikimedia_commons() -> None:
    line = summarise_credits([photo("CC BY-SA 4.0", creator=None)]).credits_line
    assert line is not None and "CC BY-SA work by Wikimedia Commons contributors," in line


def test_a_makers_name_keeps_out_the_characters_youtube_refuses_and_is_cut_when_long() -> None:
    line = summarise_credits([photo("CC BY-SA 4.0", creator="<Ana>  " + "x" * 200)]).credits_line
    assert line is not None
    assert "<" not in line and ">" not in line
    assert "x" * 100 not in line


def test_a_plain_cc_by_photo_doesnt_open_the_video_for_sharing() -> None:
    line = summarise_credits([photo("CC BY 4.0", licence_url=BY_4_URL)]).credits_line
    assert line is not None and "may be shared" not in line


def test_an_entry_with_no_readable_licence_is_never_dropped_it_is_treated_as_cc_by() -> None:
    page = "https://commons.wikimedia.org/wiki/File:Odd.jpg"
    summary = summarise_credits([photo(None, source_page=page), photo("GFDL", source_page=None)])
    assert summary.credits_line == f"Photos edited, credited on screen. Licences: {page}"


def test_an_entry_of_an_unknown_kind_or_with_odd_values_is_treated_as_a_possible_cc_by() -> None:
    odd_entries: list[Mapping[str, object]] = [
        {"kind": "mystery", "source_page": "https://commons.wikimedia.org/wiki/File:X.jpg"},
        {"kind": "commons_photo", "licence": 4, "licence_url": 7},
    ]
    summary = summarise_credits(odd_entries)
    assert summary.credits_line == (
        "Photos edited, credited on screen. Licences: https://commons.wikimedia.org/wiki/File:X.jpg"
    )


def test_voice_and_music_entries_never_make_a_line() -> None:
    entries = [VOICE, {"kind": "music", "text": "A tune"}]
    assert summarise_credits(entries).credits_line is None


def test_an_ai_image_or_clip_sets_the_flag_and_makes_no_line() -> None:
    clip = {"kind": "ai_picture", "subject": "B", "version": None, "model": "Veo 3.1 Lite"}
    summary = summarise_credits([AI_IMAGE, clip, VOICE])
    assert summary.has_ai_content is True
    assert summary.credits_line is None


def test_ai_flag_and_line_are_worked_out_together() -> None:
    summary = summarise_credits([photo("CC BY 4.0", licence_url=BY_4_URL), AI_IMAGE])
    assert summary.has_ai_content is True
    assert summary.credits_line is not None
