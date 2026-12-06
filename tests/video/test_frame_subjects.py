"""What each line names: the picking model's answer, through a fake model, and the check that
keeps only subjects the script itself names (a real person appears only when the line names
them)."""

from collections.abc import Sequence
from dataclasses import dataclass, field

from pydantic import BaseModel

from simone.config import VIDEO_PICKING_PIN, VIDEO_PICKING_PINS
from simone.llm.errors import StepName
from simone.video.film_frames import FilmFrame
from simone.video.frame_subjects import (
    FrameSubjects,
    NamedSubject,
    keep_only_subjects_the_script_names,
)
from simone.video.picture_chooser import NAME_SUBJECTS_SYSTEM_PROMPT, ModelPictureChooser

FRAME = FilmFrame(
    number=2,
    voiceover="He told senators that Nvidia's chips stay in America.",
    scene="A hearing room in Washington.",
)
EARLIER_LINES = ["Jensen Huang flew to Washington on Tuesday."]


@dataclass
class FakeModel:
    answers: list[BaseModel]
    calls: list[tuple[StepName, str, str]] = field(default_factory=list)

    def structured[T: BaseModel](
        self,
        step: StepName,
        *,
        system: str,
        user: str,
        schema: type[T],
        images: Sequence[str] = (),
    ) -> T:
        self.calls.append((step, system, user))
        return schema.model_validate(self.answers.pop(0).model_dump())


def subjects(*named: tuple[str, str], era: str = "modern") -> FrameSubjects:
    return FrameSubjects.model_validate(
        {"subjects": [{"name": name, "kind": kind} for name, kind in named], "era": era}
    )


class TestTheModelCall:
    def test_it_reads_the_line_the_scene_and_the_script_so_far(self) -> None:
        model = FakeModel([subjects(("Jensen Huang", "person"), ("Nvidia", "organisation"))])
        answer = ModelPictureChooser(model).name_frame_subjects(FRAME, EARLIER_LINES)
        [(step, system, user)] = model.calls
        assert step == "name_frame_subjects"
        assert system == NAME_SUBJECTS_SYSTEM_PROMPT
        assert FRAME.voiceover in user and FRAME.scene in user
        assert EARLIER_LINES[0] in user
        assert [s.name for s in answer.subjects] == ["Jensen Huang", "Nvidia"]
        assert answer.era == "modern"

    def test_a_person_the_script_never_names_is_dropped(self) -> None:
        model = FakeModel(
            [
                subjects(
                    ("Jensen Huang", "person"), ("Donald Trump", "person"), ("Nvidia", "company")
                )
            ]
        )
        answer = ModelPictureChooser(model).name_frame_subjects(FRAME, EARLIER_LINES)
        assert [s.name for s in answer.subjects] == ["Jensen Huang", "Nvidia"]

    def test_the_prompt_forbids_adding_people_the_line_doesnt_name(self) -> None:
        prompt = NAME_SUBJECTS_SYSTEM_PROMPT.casefold()
        assert "only" in prompt and "names" in prompt
        assert "pronoun" in prompt
        assert "never add a person" in prompt

    def test_it_runs_on_the_picking_model(self) -> None:
        assert VIDEO_PICKING_PINS.steps["name_frame_subjects"] == VIDEO_PICKING_PIN


class TestOnlyNamedSubjects:
    def test_a_name_in_the_line_is_kept(self) -> None:
        kept = keep_only_subjects_the_script_names(
            [NamedSubject(name="Nvidia", kind="organisation")], FRAME, []
        )
        assert [s.name for s in kept] == ["Nvidia"]

    def test_a_pronoun_resolves_to_a_name_earlier_in_the_script(self) -> None:
        kept = keep_only_subjects_the_script_names(
            [NamedSubject(name="Jensen Huang", kind="person")], FRAME, EARLIER_LINES
        )
        assert [s.name for s in kept] == ["Jensen Huang"]

    def test_part_of_a_full_name_counts_as_naming_them(self) -> None:
        frame = FilmFrame(number=1, voiceover="Huang smiled.", scene="")
        kept = keep_only_subjects_the_script_names(
            [NamedSubject(name="Jensen Huang", kind="person")], frame, []
        )
        assert [s.name for s in kept] == ["Jensen Huang"]

    def test_a_name_nowhere_in_the_script_is_dropped(self) -> None:
        kept = keep_only_subjects_the_script_names(
            [NamedSubject(name="Elon Musk", kind="person")], FRAME, EARLIER_LINES
        )
        assert kept == []

    def test_the_same_subject_twice_is_kept_once(self) -> None:
        kept = keep_only_subjects_the_script_names(
            [NamedSubject(name="Nvidia", kind="organisation")] * 2, FRAME, []
        )
        assert len(kept) == 1

    def test_unknown_kinds_are_read_as_other(self) -> None:
        assert NamedSubject.model_validate({"name": "X", "kind": "company"}).kind == "organisation"
        assert NamedSubject.model_validate({"name": "X", "kind": "thing"}).kind == "other"


def test_a_general_thing_the_model_calls_other_is_dropped() -> None:
    """Seen live: for "Your cat might knock something off the table" the model listed "cat"
    (kind other). A general thing isn't named, and looking it up would fetch Wikidata's cat."""
    frame = FilmFrame(number=1, voiceover="Your cat might knock it over.", scene="")
    kept = keep_only_subjects_the_script_names(
        [NamedSubject(name="cat", kind="other"), NamedSubject(name="X", kind="thing")], frame, []
    )
    assert kept == []
