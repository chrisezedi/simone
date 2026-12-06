"""Step 1, finding pictures: search broadening, candidates, the fallback order, and reuse of
frames already saved. Every outside service is a fake; the probe reads the fake file's bytes."""

from collections.abc import Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from simone.llm.errors import LLMCallError
from simone.tracing import JsonValue, NoopRunSpan, NoopSpan, Span, StageKind
from simone.video.film_frames import FilmFrame
from simone.video.finding_pictures import (
    PictureFindingTools,
    ai_picture_prompt,
    choose_candidates,
    find_pictures,
    pictures_already_found,
    search_with_broadening,
)
from simone.video.frame_pictures import FramePicture
from simone.video.frame_subjects import FrameSubjects, NamedSubject, SubjectKind
from simone.video.media_checks import ProbedMedia, ProbedStream
from simone.video.openrouter_media_client import GeneratedPicture, MediaCallError
from simone.video.openverse_client import (
    DownloadedFile,
    OpenverseLimitReachedError,
    OpenversePhoto,
)
from simone.video.picture_chooser import PhotoPick, PhotoRejection, PhotoSearches
from simone.video.video_steps import VideoStepError, VideoStoppedError
from simone.video.video_working_folder import VideoWorkingFolder
from simone.video.wikimedia_client import (
    CommonsFile,
    ImageProperty,
    WikidataEntity,
    WikimediaUnavailableError,
)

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
    flickr_results: dict[str, list[OpenversePhoto]] = field(default_factory=dict)
    flickr_searches: list[str] = field(default_factory=list)

    def search_photos(self, phrase: str, *, allow_flickr: bool = False) -> list[OpenversePhoto]:
        if self.limit_reached:
            raise OpenverseLimitReachedError
        if allow_flickr:
            self.flickr_searches.append(phrase)
            return list(self.results.get(phrase, [])) + list(self.flickr_results.get(phrase, []))
        self.searches.append(phrase)
        return list(self.results.get(phrase, []))

    def download(self, url: str) -> DownloadedFile | None:
        self.downloads.append(url)
        if url in self.broken_downloads:
            return None
        return DownloadedFile(data=GOOD_PICTURE, content_type="image/jpeg")


NOTHING_NAMED = FrameSubjects(subjects=[], era="modern")


@dataclass
class FakeChooser:
    """``pick`` answers every pick; ``picks_in_turn``, when given, answers them in order."""

    pick: PhotoPick | None
    searches: PhotoSearches = field(
        default_factory=lambda: PhotoSearches(
            search_phrase="cat pushing glass", broader_search_phrase="cat glass"
        )
    )
    subjects: FrameSubjects | None = field(default_factory=lambda: NOTHING_NAMED)  # None: fails
    picks_in_turn: list[PhotoPick] = field(default_factory=list)
    thumbnails_seen: list[int] = field(default_factory=list)
    subjects_asked: list[tuple[int, list[str]]] = field(default_factory=list)
    subjects_told: list[FrameSubjects] = field(default_factory=list)

    def name_frame_subjects(self, frame: FilmFrame, earlier_lines: Sequence[str]) -> FrameSubjects:
        self.subjects_asked.append((frame.number, list(earlier_lines)))
        if self.subjects is None:
            raise LLMCallError("name_frame_subjects", "timeout", "slow")
        return self.subjects

    def write_photo_searches(self, frame: FilmFrame) -> PhotoSearches:
        return self.searches

    def pick_photo(
        self, frame: FilmFrame, thumbnails: Sequence[str], subjects: FrameSubjects
    ) -> PhotoPick:
        self.thumbnails_seen.append(len(thumbnails))
        self.subjects_told.append(subjects)
        if self.picks_in_turn:
            return self.picks_in_turn.pop(0)
        if self.pick is None:
            raise LLMCallError("pick_video_picture", "timeout", "slow")
        return self.pick


def commons_file(title: str, **changes: object) -> CommonsFile:
    base = CommonsFile(
        title=f"File:{title}",
        page_url=f"https://commons.wikimedia.org/wiki/File:{title}",
        picture_url=f"https://upload.wikimedia.org/{title}",
        width=1080,
        height=1440,
        mime="image/jpeg",
        artist="Anders",
        licence_name="CC BY 4.0",
        licence_url="https://creativecommons.org/licenses/by/4.0",
        restrictions="personality",
        categories=["Jen-Hsun Huang in 2026"],
        date_taken="2026-04-09",
        is_logo=False,
    )
    return base.model_copy(update=changes)


@dataclass
class FakeCommons:
    entities: dict[str, WikidataEntity] = field(default_factory=dict)
    image_claims: dict[tuple[str, ImageProperty], list[str]] = field(default_factory=dict)
    files: dict[str, CommonsFile] = field(default_factory=dict)  # by file name, no "File:"
    depicting: dict[str, list[CommonsFile]] = field(default_factory=dict)
    unavailable: bool = False
    lookups: list[str] = field(default_factory=list)
    downloads: list[str] = field(default_factory=list)
    depicts_searches: list[str] = field(default_factory=list)

    def find_entity(self, name: str, kind: SubjectKind) -> WikidataEntity | None:
        self.lookups.append(name)
        if self.unavailable:
            raise WikimediaUnavailableError("down")
        return self.entities.get(name)

    def image_files(self, qid: str, image_property: ImageProperty) -> list[str]:
        return list(self.image_claims.get((qid, image_property), []))

    def file_details(self, file_names: Sequence[str], *, logos: bool = False) -> list[CommonsFile]:
        return [
            self.files[name].model_copy(update={"is_logo": logos})
            for name in file_names
            if name in self.files
        ]

    def files_depicting(self, qid: str, limit: int = 5) -> list[CommonsFile]:
        self.depicts_searches.append(qid)
        return list(self.depicting.get(qid, []))[:limit]

    def download(self, url: str) -> DownloadedFile | None:
        self.downloads.append(url)
        return DownloadedFile(data=GOOD_PICTURE, content_type="image/jpeg")


@dataclass
class RecordingSpan(NoopSpan):
    outputs: list[JsonValue] = field(default_factory=list)

    def set_output(self, output: JsonValue) -> None:
        self.outputs.append(output)


@dataclass
class RecordingRunSpan(NoopRunSpan):
    stages: list[tuple[str, RecordingSpan]] = field(default_factory=list)

    @contextmanager
    def _open(self, name: str) -> Iterator[RecordingSpan]:
        span = RecordingSpan()
        self.stages.append((name, span))
        yield span

    def stage(
        self,
        name: str,
        kind: StageKind,
        *,
        input: JsonValue,
        metadata: Mapping[str, JsonValue] | None = None,
    ) -> AbstractContextManager[Span]:
        return self._open(name)

    def frame_outputs(self) -> list[JsonValue]:
        return [span.outputs[-1] for name, span in self.stages if name.startswith("frame ")]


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
        rejected_photos=[], none_fits=False, best_photo_number=number, focal_x=0.3, focal_y=0.6
    )


def doesnt_fit(number: int = 1, reason: str | None = None) -> PhotoPick:
    """None fits; photo ``number`` is the least bad, rejected outright when ``reason`` is
    given."""
    rejections = [] if reason is None else [PhotoRejection(photo_number=number, reason=reason)]
    return PhotoPick(
        rejected_photos=rejections,
        none_fits=True,
        best_photo_number=number,
        focal_x=0.2,
        focal_y=0.2,
    )


def tools(
    library: FakeLibrary,
    chooser: FakeChooser,
    maker: FakePictureMaker | None = None,
    commons: FakeCommons | None = None,
) -> PictureFindingTools:
    return PictureFindingTools(
        library=library,
        commons=commons or FakeCommons(),
        chooser=chooser,
        picture_maker=maker or FakePictureMaker([]),
        ai_picture_model=AI_MODEL,
        probe=fake_probe,
    )


def find(
    folder: VideoWorkingFolder,
    finding_tools: PictureFindingTools,
    frames: Sequence[FilmFrame] = (FRAME,),
    trace: NoopRunSpan | None = None,
) -> list[FramePicture]:
    return find_pictures(
        frames,
        folder,
        finding_tools,
        trace or NoopRunSpan(),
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

    def test_five_photos_without_flickr_need_no_flickr_search(self) -> None:
        five = [photo(str(n)) for n in range(5)]
        library = FakeLibrary({"cat pushing glass": five}, flickr_results={"cat pushing glass": []})
        searches = PhotoSearches(search_phrase="cat pushing glass", broader_search_phrase="cat")
        search_with_broadening(library, searches, 1)
        assert library.flickr_searches == []

    def test_fewer_than_five_without_flickr_retries_once_with_flickr(self) -> None:
        library = FakeLibrary(
            {"cat pushing glass": [photo("a")], "cat": [photo("b")]},
            flickr_results={"cat pushing glass": [photo("f")]},
        )
        searches = PhotoSearches(search_phrase="cat pushing glass", broader_search_phrase="cat")
        found = search_with_broadening(library, searches, 1)
        assert [p.id for p in found] == ["a", "b", "f"]
        assert library.flickr_searches == ["cat pushing glass"]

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

    def test_the_closest_photo_is_never_one_the_picking_model_rejected(
        self, folder: VideoWorkingFolder
    ) -> None:
        library = FakeLibrary({"cat pushing glass": [photo("a"), photo("b")]})
        maker = FakePictureMaker([None, None])
        chooser = FakeChooser(doesnt_fit(2, "Getty watermark"))
        [picture] = find(folder, tools(library, chooser, maker))
        assert picture.kind == "closest_photo"
        assert picture.credit is not None
        assert picture.credit.openverse_id == "a"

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


class TestAIPicturesNeverShowRealPeople:
    """An AI picture is made up, so it must never show a real, named person: a realistic fake
    photo of someone in a news story could mislead viewers. Real CC photos of people are fine."""

    def test_the_prompt_forbids_showing_a_real_person(self) -> None:
        frame = FilmFrame(
            number=1,
            voiceover="After hearing from Washington, Nvidia brought back its chief, Jensen Huang.",
            scene="Jensen Huang returns to Nvidia.",
        )
        prompt = ai_picture_prompt(frame).casefold()
        assert "never show a real, named person" in prompt
        assert "setting, objects or places" in prompt


JENSEN = FilmFrame(
    number=1,
    voiceover="Jensen Huang told senators the chips stay in America.",
    scene="Jensen Huang at a hearing.",
)
NAMES_JENSEN = FrameSubjects(
    subjects=[NamedSubject(name="Jensen Huang", kind="person")], era="modern"
)
JENSEN_ENTITY = WikidataEntity(id="Q305177", label="Jensen Huang", description="CEO of Nvidia")


def jensen_on_commons(**depicting: CommonsFile) -> FakeCommons:
    """His P18 is BY-SA (rejected by the rules, as on Commons today); the depicts search finds
    the files given."""
    by_sa = commons_file("Huang P18.jpg", licence_name="CC BY-SA 4.0")
    return FakeCommons(
        entities={"Jensen Huang": JENSEN_ENTITY},
        image_claims={("Q305177", "P18"): ["Huang P18.jpg"]},
        files={"Huang P18.jpg": by_sa},
        depicting={"Q305177": list(depicting.values())},
    )


class TestNamedThingsFirst:
    def test_a_named_persons_commons_photo_wins_and_openverse_isnt_searched(
        self, folder: VideoWorkingFolder
    ) -> None:
        commons = jensen_on_commons(stanford=commons_file("Huang at Stanford.jpg"))
        library = FakeLibrary({"cat pushing glass": [photo("a")]})
        chooser = FakeChooser(fits(), subjects=NAMES_JENSEN)
        [picture] = find(folder, tools(library, chooser, commons=commons), frames=[JENSEN])
        assert picture.kind == "photo"
        assert picture.credit is not None
        assert picture.credit.source == "wikimedia"
        assert picture.credit.wikidata_qid == "Q305177"
        assert picture.credit.commons_file == "File:Huang at Stanford.jpg"
        assert picture.credit.license == "CC BY 4.0"
        assert picture.credit.creator == "Anders"
        assert picture.search_phrases == ["Jensen Huang"]
        assert library.searches == []
        assert chooser.thumbnails_seen == [1]  # the BY-SA P18 never reached the picking model
        assert chooser.subjects_told == [NAMES_JENSEN]

    def test_p18_comes_before_the_depicts_search(self, folder: VideoWorkingFolder) -> None:
        commons = jensen_on_commons(stanford=commons_file("Huang at Stanford.jpg"))
        commons.files["Huang P18.jpg"] = commons_file("Huang P18.jpg")  # now CC BY
        chooser = FakeChooser(fits(1), subjects=NAMES_JENSEN)
        [picture] = find(folder, tools(FakeLibrary({}), chooser, commons=commons), [JENSEN])
        assert picture.credit is not None
        assert picture.credit.commons_file == "File:Huang P18.jpg"
        assert chooser.thumbnails_seen == [2]

    def test_files_failing_the_rules_never_reach_the_picking_model(
        self, folder: VideoWorkingFolder
    ) -> None:
        commons = jensen_on_commons(
            satire=commons_file("Huang meme.jpg", categories=["Internet memes"]),
            old=commons_file("Huang 1990.jpg", date_taken="1990-01-01"),
            trademarked=commons_file("Huang logo shirt.jpg", restrictions="trademarked"),
        )
        maker = FakePictureMaker([GOOD_PICTURE])
        chooser = FakeChooser(fits(), subjects=NAMES_JENSEN)
        trace = RecordingRunSpan()
        [picture] = find(
            folder,
            tools(FakeLibrary({}), chooser, maker, commons=commons),
            [JENSEN],
            trace=trace,
        )
        assert picture.kind == "ai"
        assert chooser.thumbnails_seen == []  # nothing passed; Openverse found nothing either
        [output] = trace.frame_outputs()
        assert isinstance(output, dict)
        rejected = output["rejected"]
        assert isinstance(rejected, list)
        assert len(rejected) == 4  # the BY-SA P18 and the three above

    def test_when_no_commons_photo_fits_openverse_is_tried(
        self, folder: VideoWorkingFolder
    ) -> None:
        commons = jensen_on_commons(stanford=commons_file("Huang at Stanford.jpg"))
        library = FakeLibrary({"cat pushing glass": [photo("a")]})
        chooser = FakeChooser(None, subjects=NAMES_JENSEN, picks_in_turn=[doesnt_fit(1), fits(1)])
        [picture] = find(folder, tools(library, chooser, commons=commons), [JENSEN])
        assert picture.credit is not None
        assert (picture.credit.source, picture.credit.openverse_id) == ("openverse", "a")
        assert chooser.thumbnails_seen == [1, 1]  # Commons alone, then Openverse alone

    def test_a_line_naming_nothing_skips_commons(self, folder: VideoWorkingFolder) -> None:
        commons = FakeCommons()
        library = FakeLibrary({"cat pushing glass": [photo("a")]})
        find(folder, tools(library, FakeChooser(fits()), commons=commons))
        assert commons.lookups == []

    def test_an_unknown_name_goes_to_openverse(self, folder: VideoWorkingFolder) -> None:
        library = FakeLibrary({"cat pushing glass": [photo("a")]})
        chooser = FakeChooser(fits(), subjects=NAMES_JENSEN)
        [picture] = find(folder, tools(library, chooser, commons=FakeCommons()), [JENSEN])
        assert picture.credit is not None and picture.credit.source == "openverse"

    def test_commons_being_down_goes_to_openverse(self, folder: VideoWorkingFolder) -> None:
        library = FakeLibrary({"cat pushing glass": [photo("a")]})
        chooser = FakeChooser(fits(), subjects=NAMES_JENSEN)
        commons = FakeCommons(unavailable=True)
        [picture] = find(folder, tools(library, chooser, commons=commons), [JENSEN])
        assert picture.credit is not None and picture.credit.source == "openverse"

    def test_a_failed_subjects_call_counts_as_naming_nothing(
        self, folder: VideoWorkingFolder
    ) -> None:
        library = FakeLibrary({"cat pushing glass": [photo("a")]})
        commons = jensen_on_commons(stanford=commons_file("Huang at Stanford.jpg"))
        chooser = FakeChooser(fits(), subjects=None)
        [picture] = find(folder, tools(library, chooser, commons=commons), [JENSEN])
        assert picture.credit is not None and picture.credit.source == "openverse"
        assert commons.lookups == []

    def test_the_subjects_call_gets_the_earlier_lines(self, folder: VideoWorkingFolder) -> None:
        library = FakeLibrary({"cat pushing glass": [photo("a"), photo("b")]})
        chooser = FakeChooser(fits())
        second = FilmFrame(number=2, voiceover="He smiled.", scene="")
        find(folder, tools(library, chooser), frames=[JENSEN, second])
        assert chooser.subjects_asked == [(1, []), (2, [JENSEN.voiceover])]

    def test_an_organisations_logo_is_a_last_resort(self, folder: VideoWorkingFolder) -> None:
        nvidia = WikidataEntity(id="Q182477", label="Nvidia", description="company")
        logo = commons_file("NVIDIA logo.svg", mime="image/svg+xml", restrictions="")
        commons = FakeCommons(
            entities={"Nvidia": nvidia},
            image_claims={("Q182477", "P154"): ["NVIDIA logo.svg"]},
            files={"NVIDIA logo.svg": logo},
        )
        frame = FilmFrame(number=1, voiceover="Nvidia grew.", scene="")
        names_nvidia = FrameSubjects(
            subjects=[NamedSubject(name="Nvidia", kind="organisation")], era="modern"
        )
        chooser = FakeChooser(fits(), subjects=names_nvidia)
        [picture] = find(folder, tools(FakeLibrary({}), chooser, commons=commons), [frame])
        assert picture.credit is not None
        assert picture.credit.commons_file == "File:NVIDIA logo.svg"

    def test_a_logo_isnt_offered_when_a_photo_passes(self, folder: VideoWorkingFolder) -> None:
        nvidia = WikidataEntity(id="Q182477", label="Nvidia", description="company")
        commons = FakeCommons(
            entities={"Nvidia": nvidia},
            image_claims={
                ("Q182477", "P18"): ["Nvidia HQ.jpg"],
                ("Q182477", "P154"): ["NVIDIA logo.svg"],
            },
            files={
                "NVIDIA logo.svg": commons_file("NVIDIA logo.svg", mime="image/svg+xml"),
                "Nvidia HQ.jpg": commons_file("Nvidia HQ.jpg"),
            },
        )
        frame = FilmFrame(number=1, voiceover="Nvidia grew.", scene="")
        names_nvidia = FrameSubjects(
            subjects=[NamedSubject(name="Nvidia", kind="organisation")], era="modern"
        )
        chooser = FakeChooser(fits(), subjects=names_nvidia)
        find(folder, tools(FakeLibrary({}), chooser, commons=commons), [frame])
        assert chooser.thumbnails_seen == [1]

    @pytest.mark.parametrize("kind", ["organisation", "place", "event", "product"])
    def test_only_people_use_the_depicts_search(
        self, folder: VideoWorkingFolder, kind: SubjectKind
    ) -> None:
        """A depicts result for a company or a place is often a photo of someone at it (a
        TechCrunch event gave "Douglas Leone in 2013"), so only its own image is used."""
        techcrunch = WikidataEntity(id="Q2", label="TechCrunch", description="website")
        commons = FakeCommons(
            entities={"TechCrunch": techcrunch},
            depicting={"Q2": [commons_file("Douglas Leone in 2013.jpg")]},
        )
        frame = FilmFrame(number=1, voiceover="TechCrunch reported it.", scene="")
        named = FrameSubjects(subjects=[NamedSubject(name="TechCrunch", kind=kind)], era="modern")
        library = FakeLibrary({"cat pushing glass": [photo("a")]})
        chooser = FakeChooser(fits(), subjects=named)
        [picture] = find(folder, tools(library, chooser, commons=commons), [frame])
        assert commons.depicts_searches == []
        assert picture.credit is not None and picture.credit.source == "openverse"

    def test_a_depicts_result_showing_someone_else_too_is_rejected(
        self, folder: VideoWorkingFolder
    ) -> None:
        commons = jensen_on_commons(
            trump=commons_file("President Donald J. Trump arrives in Beijing.jpg"),
            khanna=commons_file("Jensen huang and ro khanna stanford.jpg"),
            alone=commons_file("Jensen huang stanford 008.jpg"),
        )
        chooser = FakeChooser(fits(), subjects=NAMES_JENSEN)
        trace = RecordingRunSpan()
        [picture] = find(
            folder, tools(FakeLibrary({}), chooser, commons=commons), [JENSEN], trace=trace
        )
        assert picture.credit is not None
        assert picture.credit.commons_file == "File:Jensen huang stanford 008.jpg"
        assert chooser.thumbnails_seen == [1]
        [output] = trace.frame_outputs()
        assert isinstance(output, dict)
        assert output["rejected"] == [
            "File:Huang P18.jpg: licence not allowed: CC BY-SA 4.0",
            "File:President Donald J. Trump arrives in Beijing.jpg: "
            "its title doesn't name Jensen Huang",
            "File:Jensen huang and ro khanna stanford.jpg: "
            "its title shows Jensen Huang with someone else",
        ]

    def test_a_commons_photo_used_for_one_frame_isnt_used_again(
        self, folder: VideoWorkingFolder
    ) -> None:
        commons = jensen_on_commons(a=commons_file("Huang A.jpg"), b=commons_file("Huang B.jpg"))
        chooser = FakeChooser(fits(), subjects=NAMES_JENSEN)
        second = FilmFrame(number=2, voiceover="Huang smiled.", scene="")
        pictures = find(folder, tools(FakeLibrary({}), chooser, commons=commons), [JENSEN, second])
        files = [p.credit.commons_file for p in pictures if p.credit is not None]
        assert files == ["File:Huang A.jpg", "File:Huang B.jpg"]


class TestReusingThePreviousPicture:
    def test_when_nothing_fits_and_ai_fails_the_previous_frames_picture_is_reused(
        self, folder: VideoWorkingFolder
    ) -> None:
        library = FakeLibrary({"cat pushing glass": [photo("a"), photo("b")]})
        chooser = FakeChooser(None, picks_in_turn=[fits(1), doesnt_fit(1)])
        maker = FakePictureMaker([None, None])
        second = FilmFrame(number=2, voiceover="It falls.", scene="A glass falling.")
        first, reused = find(folder, tools(library, chooser, maker), frames=[FRAME, second])
        assert reused.kind == "reused"
        assert reused.reused_from_frame == 1
        assert reused.credit == first.credit
        assert reused.file_name == "frame-02.jpg"
        assert (folder.pictures_dir / "frame-02.jpg").read_bytes() == GOOD_PICTURE

    def test_a_resumed_run_reuses_the_saved_previous_picture(
        self, folder: VideoWorkingFolder
    ) -> None:
        library = FakeLibrary({"cat pushing glass": [photo("a")]})
        find(folder, tools(library, FakeChooser(fits())), frames=[FRAME])
        second = FilmFrame(number=2, voiceover="It falls.", scene="A glass falling.")
        maker = FakePictureMaker([None, None])

        _, reused = find(
            folder, tools(library, FakeChooser(doesnt_fit()), maker), frames=[FRAME, second]
        )

        assert (reused.kind, reused.reused_from_frame) == ("reused", 1)


class TestTrace:
    def test_each_frame_records_its_subjects_counts_rejections_and_winner(
        self, folder: VideoWorkingFolder
    ) -> None:
        commons = jensen_on_commons(stanford=commons_file("Huang at Stanford.jpg"))
        library = FakeLibrary({"cat pushing glass": [photo("a"), photo("b")]})
        chooser = FakeChooser(
            None,
            subjects=NAMES_JENSEN,
            picks_in_turn=[doesnt_fit(1, "Getty watermark"), fits(2)],
        )
        trace = RecordingRunSpan()
        find(folder, tools(library, chooser, commons=commons), [JENSEN], trace=trace)
        [output] = trace.frame_outputs()
        assert output == {
            "subjects": [{"name": "Jensen Huang", "kind": "person"}],
            "era": "modern",
            "wikidata_qids": {"Jensen Huang": "Q305177"},
            "candidates": {"wikimedia": 1, "openverse": 2},
            "rejected": [
                "File:Huang P18.jpg: licence not allowed: CC BY-SA 4.0",
                "wikimedia photo 1: Getty watermark",
            ],
            "won": "openverse",
        }
