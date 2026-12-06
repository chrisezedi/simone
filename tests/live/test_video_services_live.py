"""The video agent's outside services, for real: one test each. About 5 cents in all (the
voice ~0.3 cents, the picking call a fraction of a cent, one AI picture ~4 cents); Openverse,
Wikidata, Commons and the HyperFrames render are free.

Run: SIMONE_LIVE=1 uv run pytest tests/live/test_video_services_live.py -v -s
"""

import base64
import shutil
import subprocess
from pathlib import Path

import pytest

from simone.config import (
    HYPERFRAMES_VERSION,
    VIDEO_AI_PICTURE_MODEL,
    VIDEO_PICKING_PINS,
    VIDEO_VOICE,
    load_settings_from_env,
)
from simone.llm.client import LLMClient
from simone.video.film_frames import FilmFrame
from simone.video.finding_pictures import choose_candidates
from simone.video.frame_pictures import FramePicture
from simone.video.frame_timing import time_frames_by_share_of_characters
from simone.video.hyperframes_render import HyperFramesRenderer, hyperframes_command
from simone.video.media_checks import picture_problem, probe_media, video_problem, voice_problem
from simone.video.named_thing_photos import another_person_in
from simone.video.openrouter_media_client import OpenRouterMediaClient
from simone.video.openverse_client import OpenverseClient
from simone.video.picture_chooser import ModelPictureChooser
from simone.video.render_page import prepare_render_project
from simone.video.video_working_folder import VideoWorkingFolder
from simone.video.wikimedia_client import WikimediaClient, commons_file_problem

FRAME = FilmFrame(
    number=1,
    voiceover="Your cat might knock something off the table without meaning to.",
    scene="A cat next to a glass on a table.",
)


@pytest.mark.live
def test_openverse_finds_cc_photos_and_the_picking_model_picks_one() -> None:
    openverse = OpenverseClient()
    candidates = choose_candidates(openverse.search_photos("cat table"))
    assert candidates
    assert all(photo.license in {"by", "cc0", "pdm"} for photo in candidates)
    thumbnails: list[str] = []
    for photo in candidates[:3]:
        assert photo.thumbnail is not None
        downloaded = openverse.download(photo.thumbnail)
        assert downloaded is not None
        thumbnails.append("data:image/jpeg;base64," + base64.b64encode(downloaded.data).decode())
    model = LLMClient(load_settings_from_env(), VIDEO_PICKING_PINS)
    chooser = ModelPictureChooser(model)
    searches = chooser.write_photo_searches(FRAME)
    subjects = chooser.name_frame_subjects(FRAME, [])
    pick = chooser.pick_photo(FRAME, thumbnails, subjects)
    model.flush()
    print(f"\nsubjects: {subjects}\nsearches: {searches}\npick: {pick}")
    assert searches.search_phrase
    assert 1 <= pick.best_photo_number <= len(thumbnails)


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
def test_an_ai_picture_is_tall_and_big_enough(tmp_path: Path) -> None:
    client = OpenRouterMediaClient(load_settings_from_env().openrouter_api_key)
    picture = client.make_picture(
        "A natural photo of a cat beside a glass.", VIDEO_AI_PICTURE_MODEL
    )
    path = tmp_path / "ai.img"
    path.write_bytes(picture.data)
    print(f"\n{picture.mime_type}, cost {picture.cost_usd}")
    assert picture_problem(probe_media(path)) is None


@pytest.mark.live
@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_hyperframes_renders_a_two_frame_page(tmp_path: Path) -> None:
    folder = VideoWorkingFolder(tmp_path)
    folder.pictures_dir.mkdir()
    for number, colour in ((1, "red"), (2, "blue")):
        subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color=c={colour}:s=720x1280",
             "-frames:v", "1", str(folder.picture_path(number, "png"))],
            check=True,
        )  # fmt: skip
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
         str(folder.voice_path)],
        check=True,
    )  # fmt: skip
    pictures = [
        FramePicture(
            frame_number=number,
            file_name=f"frame-{number:02d}.png",
            kind="ai",
            focal_x=0.5,
            focal_y=0.5,
            credit=None,
            ai_model="test",
            search_phrases=[],
        )
        for number in (1, 2)
    ]
    timings = time_frames_by_share_of_characters(["one two", "three four"], voice_seconds=3.0)
    project = prepare_render_project(folder, pictures, timings)
    output = tmp_path / "video.mp4"
    HyperFramesRenderer(hyperframes_command(HYPERFRAMES_VERSION), time_limit_seconds=300).render(
        project, output, lambda: False
    )
    assert video_problem(probe_media(output), expected_seconds=timings.total_seconds) is None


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
