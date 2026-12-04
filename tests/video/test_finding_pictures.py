"""Step 1, finding pictures: search broadening, candidates, the fallback order, and reuse of
frames already saved. Every outside service is a fake; the probe reads the fake file's bytes."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from simone.llm.errors import LLMCallError
from simone.tracing import NoopRunSpan
from simone.video.film_frames import FilmFrame
from simone.video.finding_pictures import (
    PictureFindingTools,
    choose_candidates,
    find_pictures,
    pictures_already_found,
    search_with_broadening,
)
from simone.video.frame_pictures import FramePicture
from simone.video.media_checks import ProbedMedia, ProbedStream
from simone.video.openrouter_media_client import GeneratedPicture, MediaCallError
from simone.video.openverse_client import (
    DownloadedFile,
    OpenverseLimitReachedError,
    OpenversePhoto,
)
from simone.video.picture_chooser import PhotoPick, PhotoSearches
from simone.video.video_steps import VideoStepError, VideoStoppedError
from simone.video.video_working_folder import VideoWorkingFolder

GOOD_PICTURE = b"GOOD picture"
SMALL_PICTURE = b"SMALL picture"
AI_MODEL = "google/gemini-nano-banana-2.1"
FRAME = FilmFrame(number=1, voiceover="A cat taps a glass.", scene="A cat and a glass.")


def fake_probe(path: Path) -> ProbedMedia | None:
    data = path.read_bytes() if path.is_file() else b""
    if data.startswith(b"GOOD"):
        size = (1000, 1000)
    elif data.startswith(b"SMALL"):
        size = (400, 300)
    else:
        return None
    stream = ProbedStream(codec_type="video", codec_name="mjpeg", width=size[0], height=size[1])
    return ProbedMedia(format_name="jpeg_pipe", duration_seconds=None, streams=[stream])


def photo(
    photo_id: str, width: int | None = 1024, height: int | None = 768, filetype: str = "jpg"
) -> OpenversePhoto:
    return OpenversePhoto(
        id=photo_id,
        title=f"Photo {photo_id}",
        creator="Ann",
        license="by",
        license_version="4.0",
        foreign_landing_url=f"https://example.org/{photo_id}",
        url=f"https://example.org/{photo_id}.jpg",
        thumbnail=f"https://example.org/{photo_id}/thumb",
        width=width,
        height=height,
        filetype=filetype,
    )


@dataclass
class FakeLibrary:
    results: dict[str, list[OpenversePhoto]]
    broken_downloads: set[str] = field(default_factory=set)
    searches: list[str] = field(default_factory=list)
    downloads: list[str] = field(default_factory=list)
    limit_reached: bool = False

    def search_photos(self, phrase: str) -> list[OpenversePhoto]:
        self.searches.append(phrase)
        if self.limit_reached:
            raise OpenverseLimitReachedError
        return list(self.results.get(phrase, []))

    def download(self, url: str) -> DownloadedFile | None:
        self.downloads.append(url)
        if url in self.broken_downloads:
            return None
        return DownloadedFile(data=GOOD_PICTURE, content_type="image/jpeg")


@dataclass
class FakeChooser:
    pick: PhotoPick | None
    searches: PhotoSearches = field(
        default_factory=lambda: PhotoSearches(
            search_phrase="cat pushing glass", broader_search_phrase="cat glass"
        )
    )
    thumbnails_seen: list[int] = field(default_factory=list)

    def write_photo_searches(self, frame: FilmFrame) -> PhotoSearches:
        return self.searches

    def pick_photo(self, frame: FilmFrame, thumbnails: Sequence[str]) -> PhotoPick:
        self.thumbnails_seen.append(len(thumbnails))
        if self.pick is None:
            raise LLMCallError("pick_video_picture", "timeout", "slow")
        return self.pick


@dataclass
class FakePictureMaker:
    answers: list[bytes | None]
    prompts: list[str] = field(default_factory=list)

    def make_picture(self, prompt: str, model: str) -> GeneratedPicture:
        self.prompts.append(prompt)
        answer = self.answers.pop(0)
        if answer is None:
            raise MediaCallError("refusal", "no", 200)
        return GeneratedPicture(data=answer, mime_type="image/jpeg", cost_usd=0.04)


def fits(number: int = 1) -> PhotoPick:
    return PhotoPick(
        best_photo_number=number, best_photo_shows_the_frame=True, focal_x=0.3, focal_y=0.6
    )


def doesnt_fit(number: int = 1) -> PhotoPick:
    return PhotoPick(
        best_photo_number=number, best_photo_shows_the_frame=False, focal_x=0.2, focal_y=0.2
    )


def tools(
    library: FakeLibrary, chooser: FakeChooser, maker: FakePictureMaker | None = None
) -> PictureFindingTools:
    return PictureFindingTools(
        library=library,
        chooser=chooser,
        picture_maker=maker or FakePictureMaker([]),
        ai_picture_model=AI_MODEL,
        probe=fake_probe,
    )


def find(
    folder: VideoWorkingFolder,
    finding_tools: PictureFindingTools,
    frames: Sequence[FilmFrame] = (FRAME,),
) -> list[FramePicture]:
    return find_pictures(
        frames,
        folder,
        finding_tools,
        NoopRunSpan(),
        should_stop=lambda: False,
        on_frame_found=lambda _: None,
    )


@pytest.fixture
def folder(tmp_path: Path) -> VideoWorkingFolder:
    return VideoWorkingFolder(tmp_path / "b_1")


class TestSearching:
    def test_five_photos_from_the_first_search_are_enough(self) -> None:
        five = [photo(str(n)) for n in range(5)]
        library = FakeLibrary({"cat pushing glass": five})
        searches = PhotoSearches(search_phrase="cat pushing glass", broader_search_phrase="cat")
        assert search_with_broadening(library, searches, 1) == five
        assert library.searches == ["cat pushing glass"]

    def test_fewer_than_five_adds_one_broader_search_without_repeats(self) -> None:
        library = FakeLibrary({"cat pushing glass": [photo("a")], "cat": [photo("a"), photo("b")]})
        searches = PhotoSearches(search_phrase="cat pushing glass", broader_search_phrase="cat")
        found = search_with_broadening(library, searches, 1)
        assert [p.id for p in found] == ["a", "b"]
        assert library.searches == ["cat pushing glass", "cat"]

    def test_openverses_limit_fails_the_step_plainly(self, folder: VideoWorkingFolder) -> None:
        library = FakeLibrary({}, limit_reached=True)
        with pytest.raises(VideoStepError) as caught:
            find(folder, tools(library, FakeChooser(fits())))
        assert caught.value.reason == "Openverse's search limit was reached. Try again later"


class TestCandidates:
    def test_tall_photos_come_first_then_the_largest(self) -> None:
        wide_small = photo("wide_small", 1000, 700)
        wide_large = photo("wide_large", 3000, 2000)
        tall = photo("tall", 800, 1200)
        unknown = photo("unknown", None, None)
        ranked = choose_candidates([unknown, wide_small, wide_large, tall])
        assert [p.id for p in ranked] == ["tall", "wide_large", "wide_small", "unknown"]

    def test_small_photos_and_other_file_types_are_left_out(self) -> None:
        ranked = choose_candidates(
            [photo("small", 800, 500), photo("tiff", filetype="tiff"), photo("ok")]
        )
        assert [p.id for p in ranked] == ["ok"]

    def test_at_most_eight(self) -> None:
        assert len(choose_candidates([photo(str(n)) for n in range(20)])) == 8


class TestFallbackOrder:
    def test_a_photo_that_fits_is_used_with_its_credit_and_focal_point(
        self, folder: VideoWorkingFolder
    ) -> None:
        library = FakeLibrary({"cat pushing glass": [photo(str(n)) for n in range(5)]})
        [picture] = find(folder, tools(library, FakeChooser(fits(2))))
        assert picture.kind == "photo"
        assert picture.credit is not None
        assert picture.credit.openverse_id == "1"
        assert (picture.focal_x, picture.focal_y) == (0.3, 0.6)
        assert (folder.pictures_dir / picture.file_name).read_bytes() == GOOD_PICTURE
        assert picture.file_name == "frame-01.jpg"

    def test_no_fit_makes_an_ai_picture(self, folder: VideoWorkingFolder) -> None:
        library = FakeLibrary({"cat pushing glass": [photo("a")]})
        maker = FakePictureMaker([GOOD_PICTURE])
        [picture] = find(folder, tools(library, FakeChooser(doesnt_fit()), maker))
        assert (picture.kind, picture.ai_model, picture.credit) == ("ai", AI_MODEL, None)
        assert "No text" in maker.prompts[0]
        assert "A cat taps a glass." in maker.prompts[0]

    def test_a_photo_that_fits_but_wont_download_falls_back_to_ai(
        self, folder: VideoWorkingFolder
    ) -> None:
        library = FakeLibrary(
            {"cat pushing glass": [photo("a")]}, broken_downloads={"https://example.org/a.jpg"}
        )
        maker = FakePictureMaker([GOOD_PICTURE])
        [picture] = find(folder, tools(library, FakeChooser(fits()), maker))
        assert picture.kind == "ai"
        assert library.downloads.count("https://example.org/a.jpg") >= 2  # fetched again once

    def test_an_ai_picture_is_tried_twice(self, folder: VideoWorkingFolder) -> None:
        maker = FakePictureMaker([None, GOOD_PICTURE])
        [picture] = find(folder, tools(FakeLibrary({}), FakeChooser(fits()), maker))
        assert picture.kind == "ai"
        assert len(maker.prompts) == 2

    def test_when_both_ai_tries_fail_the_closest_photo_is_used(
        self, folder: VideoWorkingFolder
    ) -> None:
        library = FakeLibrary({"cat pushing glass": [photo("a"), photo("b")]})
        maker = FakePictureMaker([None, SMALL_PICTURE])  # a refusal, then too small
        [picture] = find(folder, tools(library, FakeChooser(doesnt_fit(2)), maker))
        assert picture.kind == "closest_photo"
        assert picture.credit is not None
        assert picture.credit.openverse_id == "b"  # the picking model's best, though not a fit
        assert (picture.focal_x, picture.focal_y) == (0.2, 0.2)
        assert sorted(p.name for p in folder.pictures_dir.iterdir()) == [
            "frame-01.jpg",
            "frame-01.json",
        ]

    def test_with_no_photo_and_no_ai_picture_the_step_fails_for_that_frame(
        self, folder: VideoWorkingFolder
    ) -> None:
        maker = FakePictureMaker([None, None])
        with pytest.raises(VideoStepError) as caught:
            find(folder, tools(FakeLibrary({}), FakeChooser(fits()), maker))
        assert (caught.value.step, caught.value.reason) == (
            "finding_pictures",
            "Couldn't find a picture for frame 1",
        )

    def test_a_failed_pick_falls_back_to_ai(self, folder: VideoWorkingFolder) -> None:
        library = FakeLibrary({"cat pushing glass": [photo("a")]})
        maker = FakePictureMaker([GOOD_PICTURE])
        [picture] = find(folder, tools(library, FakeChooser(None), maker))
        assert picture.kind == "ai"


class TestNoRepeats:
    def test_a_photo_used_for_one_frame_isnt_used_for_another(
        self, folder: VideoWorkingFolder
    ) -> None:
        library = FakeLibrary({"cat pushing glass": [photo("a"), photo("b")]})
        second = FilmFrame(number=2, voiceover="It taps again.", scene="The cat again.")
        pictures = find(folder, tools(library, FakeChooser(fits())), frames=[FRAME, second])
        ids = [p.credit.openverse_id for p in pictures if p.credit is not None]
        assert ids == ["a", "b"]

    def test_photos_saved_for_later_frames_are_kept_out_on_a_retry(
        self, folder: VideoWorkingFolder
    ) -> None:
        library = FakeLibrary({"cat pushing glass": [photo("a"), photo("b")]})
        second = FilmFrame(number=2, voiceover="It taps again.", scene="The cat again.")
        find(folder, tools(library, FakeChooser(fits())), frames=[FRAME, second])
        folder.picture_choice_path(1).unlink()  # frame 1 is found again; frame 2 keeps "b"

        pictures = find(folder, tools(library, FakeChooser(fits())), frames=[FRAME, second])

        ids = [p.credit.openverse_id for p in pictures if p.credit is not None]
        assert ids == ["a", "b"]


class TestRetry:
    def test_saved_frames_are_reused_and_only_missing_ones_are_found(
        self, folder: VideoWorkingFolder
    ) -> None:
        library = FakeLibrary({"cat pushing glass": [photo("a"), photo("b")]})
        chooser = FakeChooser(fits())
        second = FilmFrame(number=2, voiceover="It falls.", scene="A glass falling.")
        find(folder, tools(library, chooser), frames=[FRAME])
        searches_before = len(library.searches)

        pictures = find(folder, tools(library, chooser), frames=[FRAME, second])

        assert [p.frame_number for p in pictures] == [1, 2]
        assert len(library.searches) == searches_before * 2  # frame 2 searched, frame 1 not again

    def test_a_broken_saved_picture_is_found_again(self, folder: VideoWorkingFolder) -> None:
        library = FakeLibrary({"cat pushing glass": [photo("a")]})
        find(folder, tools(library, FakeChooser(fits())))
        (folder.pictures_dir / "frame-01.jpg").write_bytes(b"broken")
        assert pictures_already_found([FRAME], folder, tools(library, FakeChooser(fits()))) is None

        [picture] = find(folder, tools(library, FakeChooser(fits())))
        assert (folder.pictures_dir / picture.file_name).read_bytes() == GOOD_PICTURE

    def test_every_frame_saved_means_the_step_is_done(self, folder: VideoWorkingFolder) -> None:
        library = FakeLibrary({"cat pushing glass": [photo("a")]})
        finding_tools = tools(library, FakeChooser(fits()))
        find(folder, finding_tools)
        found = pictures_already_found([FRAME], folder, finding_tools)
        assert found is not None
        assert found[0].kind == "photo"

    def test_a_stop_request_is_seen_between_frames(self, folder: VideoWorkingFolder) -> None:
        library = FakeLibrary({"cat pushing glass": [photo("a")]})
        with pytest.raises(VideoStoppedError):
            find_pictures(
                [FRAME],
                folder,
                tools(library, FakeChooser(fits())),
                NoopRunSpan(),
                should_stop=lambda: True,
                on_frame_found=lambda _: None,
            )
        assert library.searches == []
