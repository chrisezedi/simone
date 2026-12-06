"""The picking model's two calls, through a fake structured model."""

from collections.abc import Sequence
from dataclasses import dataclass, field

from pydantic import BaseModel

from simone.llm.errors import StepName
from simone.video.film_frames import FilmFrame
from simone.video.frame_subjects import FrameSubjects, NamedSubject
from simone.video.picture_chooser import (
    PICK_SYSTEM_PROMPT,
    ModelPictureChooser,
    PhotoPick,
    PhotoRejection,
    PhotoSearches,
)

FRAME = FilmFrame(number=1, voiceover="A cat taps the glass.", scene="A cat beside a glass.")
NOTHING_NAMED = FrameSubjects(subjects=[], era="modern")


@dataclass
class FakeModel:
    answers: list[BaseModel]
    calls: list[tuple[StepName, str, list[str]]] = field(default_factory=list)

    def structured[T: BaseModel](
        self,
        step: StepName,
        *,
        system: str,
        user: str,
        schema: type[T],
        images: Sequence[str] = (),
    ) -> T:
        self.calls.append((step, user, list(images)))
        return schema.model_validate(self.answers.pop(0).model_dump())


def test_the_searches_come_from_the_frames_words_and_scene() -> None:
    model = FakeModel([PhotoSearches(search_phrase=" cat glass ", broader_search_phrase="cat")])
    searches = ModelPictureChooser(model).write_photo_searches(FRAME)
    assert searches == PhotoSearches(search_phrase="cat glass", broader_search_phrase="cat")
    [(step, user, images)] = model.calls
    assert step == "write_photo_search"
    assert "A cat taps the glass." in user and "A cat beside a glass." in user
    assert images == []


def test_the_pick_sees_the_thumbnails_and_its_focal_point_stays_in_the_picture() -> None:
    model = FakeModel(
        [
            PhotoPick(
                rejected_photos=[],
                none_fits=False,
                best_photo_number=2,
                focal_x=1.4,
                focal_y=-1,
            )
        ]
    )
    pick = ModelPictureChooser(model).pick_photo(FRAME, ["data:a", "data:b"], NOTHING_NAMED)
    assert (pick.best_photo_number, pick.focal_x, pick.focal_y) == (2, 1.0, 0.0)
    [(step, user, images)] = model.calls
    assert step == "pick_video_picture"
    assert "There are 2 photos." in user
    assert images == ["data:a", "data:b"]


def test_the_pick_is_told_the_lines_named_subjects_and_era() -> None:
    model = FakeModel(
        [PhotoPick(rejected_photos=[], none_fits=True, best_photo_number=0, focal_x=0, focal_y=0)]
    )
    named = FrameSubjects(
        subjects=[
            NamedSubject(name="Jensen Huang", kind="person"),
            NamedSubject(name="Nvidia", kind="organisation"),
        ],
        era="modern",
    )
    ModelPictureChooser(model).pick_photo(FRAME, ["data:a"], named)
    [(_, user, _)] = model.calls
    assert "Named in this line: Jensen Huang (person), Nvidia (organisation)" in user
    assert "Era: modern" in user


def test_a_line_naming_nobody_says_so() -> None:
    model = FakeModel(
        [PhotoPick(rejected_photos=[], none_fits=True, best_photo_number=0, focal_x=0, focal_y=0)]
    )
    ModelPictureChooser(model).pick_photo(FRAME, ["data:a"], NOTHING_NAMED)
    [(_, user, _)] = model.calls
    assert "Named in this line: nobody and nothing" in user


def test_it_may_say_nothing_fits_with_its_reasons() -> None:
    rejections = [PhotoRejection(photo_number=1, reason="Getty watermark")]
    model = FakeModel(
        [
            PhotoPick(
                rejected_photos=rejections,
                none_fits=True,
                best_photo_number=1,
                focal_x=0.5,
                focal_y=0.5,
            )
        ]
    )
    pick = ModelPictureChooser(model).pick_photo(FRAME, ["data:a"], NOTHING_NAMED)
    assert pick.none_fits
    assert pick.rejected_photos == rejections


def test_the_prompt_rejects_what_the_owner_never_wants_to_see() -> None:
    prompt = " ".join(PICK_SYSTEM_PROMPT.casefold().split())  # line wrapping doesn't matter
    for must_reject in [
        "watermark",
        "getty",
        "bettmann",
        "alamy",
        "shutterstock",
        "overlaid text",
        "satire",
        "montage",
        "isn't among the named",
        "archive",
        "unrelated",
        "none_fits",
        "a weak fit counts as none",
        "even if a named person is also in the photo",
        "clearly the main subject",
        "a landmark from a different city or country",
        "plainly generic",
        "old-looking",
    ]:
        assert must_reject in prompt, must_reject
