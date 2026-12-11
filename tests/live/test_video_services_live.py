"""The video agent's outside services that the 3D video tests don't cover, for real: the voice
(about 0.3 cents) and Commons' rules for a named person's photo (free).

Run: SIMONE_LIVE=1 uv run pytest tests/live/test_video_services_live.py -v -s
"""

from pathlib import Path

import pytest

from simone.config import VIDEO_VOICE, load_settings_from_env
from simone.video.media_checks import probe_media, voice_problem
from simone.video.named_thing_photos import another_person_in
from simone.video.openrouter_media_client import OpenRouterMediaClient
from simone.video.wikimedia_client import WikimediaClient, commons_file_problem


class _Line:
    voiceover = "Your cat might knock something off the table without meaning to."


FRAME = _Line()


@pytest.mark.live
def test_the_voice_is_mp3_of_a_plausible_length(tmp_path: Path) -> None:
    client = OpenRouterMediaClient(load_settings_from_env().openrouter_api_key)
    audio = client.speak(FRAME.voiceover, VIDEO_VOICE)
    voice = tmp_path / "voice.mp3"
    voice.write_bytes(audio)
    probed = probe_media(voice)
    assert probed is not None
    assert voice_problem(probed.duration_seconds, character_count=len(FRAME.voiceover)) is None


@pytest.mark.live
def test_wikimedia_finds_a_usable_commons_photo_of_jensen_huang() -> None:
    """Free: Wikidata and Commons only. His own image (P18) is CC BY-SA, so the rules reject
    it; Commons' depicts search still finds a photo that passes them, and it downloads."""
    commons = WikimediaClient()
    entity = commons.find_entity("Jensen Huang", "person")
    assert entity is not None
    assert entity.qid == "Q305177"

    own_images = commons.file_details(commons.image_files(entity.qid, "P18"))
    assert own_images
    for file in own_images:
        problem = commons_file_problem(file, "modern")
        print(f"\nP18 {file.title}: {file.licence_name} -> {problem}")
        if "SA" in file.licence_name:
            assert problem is not None

    depicting_him_alone = [
        file
        for file in commons.files_depicting(entity.qid)
        if another_person_in(file, "Jensen Huang") is None
    ]
    candidates = own_images + depicting_him_alone
    passing = [file for file in candidates if commons_file_problem(file, "modern") is None]
    assert not any("Trump" in file.title for file in passing)
    for file in passing:
        print(f"passes: {file.title} ({file.licence_name}, {file.width}x{file.height})")
    assert passing

    downloaded = commons.download(passing[0].picture_url)  # the scaled URL, as Commons gave it
    assert downloaded is not None
    assert downloaded.data
    assert (downloaded.content_type or "").startswith("image/")
