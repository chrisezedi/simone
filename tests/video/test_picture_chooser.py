"""The picking model's two calls, through a fake structured model."""

from collections.abc import Sequence
from dataclasses import dataclass, field

from pydantic import BaseModel

from simone.llm.errors import StepName
from simone.video.film_frames import FilmFrame
from simone.video.picture_chooser import ModelPictureChooser, PhotoPick, PhotoSearches

FRAME = FilmFrame(number=1, voiceover="A cat taps the glass.", scene="A cat beside a glass.")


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
        [PhotoPick(best_photo_number=2, best_photo_shows_the_frame=True, focal_x=1.4, focal_y=-1)]
    )
    pick = ModelPictureChooser(model).pick_photo(FRAME, ["data:a", "data:b"])
    assert (pick.best_photo_number, pick.focal_x, pick.focal_y) == (2, 1.0, 0.0)
    [(step, user, images)] = model.calls
    assert step == "pick_video_picture"
    assert "There are 2 photos." in user
    assert images == ["data:a", "data:b"]
