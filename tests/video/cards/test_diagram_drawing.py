"""Animated diagrams: the check that a drawing holds only plain shapes and motion, and Opus
drawing one, looking at it and fixing it."""

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from pydantic import BaseModel

from agents.video.cards.diagram_drawing import (
    FRAMES_TO_LOOK_AT,
    DiagramRequest,
    NoDiagram,
    SpokenWord,
    draw_diagrams,
)
from agents.video.cards.diagram_page import DiagramDrawing, find_unsafe_parts
from agents.video.hyperframes_render import LOG_FILE_NAME
from agents.video.video_cost_ledger import CostLedger
from agents.video.video_steps import VideoStepError, VideoStoppedError
from core.costs import add_cost
from core.llm.client import StructuredResult
from core.llm.errors import LLMCallError, StepName
from core.prompt_store import FetchedPrompt
from tests.video.cards.test_photo_picking import USAGE

PROMPT = FetchedPrompt(name="video/draw_diagram", version=1, text="Draw it.")
CALL_COST_USD = 0.17
CARDS_IN_ORDER = ["pipe", "coil", "blades"]


def drawing(name: str = "first", **changes: object) -> DiagramDrawing:
    fields: dict[str, object] = {
        "problems": [],
        "one_idea": f"{name} idea",
        "steps": ["0: a drop falls"],
        "svg": f'<g id="{name}"><circle cx="100" cy="100" r="20" fill="#FFB020"/></g>',
        "timeline": f'show("{name}", 0.5);',
    }
    return DiagramDrawing.model_validate(fields | changes)


NOTHING_TO_FIX = drawing(svg="", timeline="")


def request(card_id: str = "pipe") -> DiagramRequest:
    return DiagramRequest(
        card_id=card_id,
        hidden_process="Water pushes the blades round.",
        whole_script="A dam. Water spins it.",
        words=[SpokenWord("Water", 0.1), SpokenWord("spins", 0.45)],
        card_seconds=6.0,
    )


@dataclass
class FakeArtist:
    answers: list[DiagramDrawing | LLMCallError]
    texts: list[str] = field(default_factory=list)
    image_counts: list[int] = field(default_factory=list)

    def structured_with_usage[T: BaseModel](
        self,
        step: StepName,
        *,
        system: str,
        user: str,
        schema: type[T],
        images: Sequence[str] = (),
    ) -> StructuredResult[T]:
        assert step == "video_draw_diagram"
        add_cost("llm", CALL_COST_USD)
        self.texts.append(user)
        self.image_counts.append(len(images))
        answer = self.answers.pop(0)
        if isinstance(answer, LLMCallError):
            raise answer
        return StructuredResult(schema.model_validate(answer.model_dump()), USAGE)


@dataclass
class FakeRenderer:
    """Renders anything, except pages holding a drawing named in ``broken`` (its motion can't
    run) or ``failing`` (HyperFrames fails)."""

    broken: str = "no such drawing"
    failing: str = "no such drawing"

    def render(self, project_dir: Path, output_path: Path, should_stop: object) -> None:
        page = (project_dir / "page").read_text()
        if self.failing in page:
            raise VideoStepError("rendering", "Couldn't render")
        if self.broken in page:
            (project_dir / LOG_FILE_NAME).write_text(
                "[page] DIAGRAM PROBLEM: nothing in the svg is called drop\n"
            )
        output_path.write_bytes(b"mp4")


def lay_out(project_dir: Path, one: DiagramDrawing, seconds: float) -> None:
    (project_dir / "page").write_text(one.svg)


def take_frames(video_path: Path, seconds: Sequence[float]) -> list[bytes]:
    return [b"jpeg" for _ in seconds]


@dataclass
class Studio:
    ledger: CostLedger
    kept: dict[str, DiagramDrawing | NoDiagram] = field(default_factory=dict)
    lines: list[str] = field(default_factory=list)

    def picture_made(self, line: str) -> None:
        self.lines.append(line)

    def draw(
        self,
        artist: FakeArtist,
        renderer: FakeRenderer | None = None,
        requests: Sequence[DiagramRequest] | None = None,
        limit: float = 4.0,
        should_stop: Callable[[], bool] = lambda: False,
        already_drawn: Mapping[str, DiagramDrawing] | None = None,
    ) -> DiagramDrawing | NoDiagram:
        draw_diagrams(
            requests or [request()],
            diagrams_already_drawn=already_drawn or {},
            card_ids_in_order=CARDS_IN_ORDER,
            artist=artist,
            prompt=PROMPT,
            renderer=renderer or FakeRenderer(),
            build_project=lay_out,
            take_frames=take_frames,
            ledger=self.ledger,
            cost_limit_usd=limit,
            progress=self,
            keep_outcome=self.kept.__setitem__,
            should_stop=should_stop,
        )
        return self.kept["pipe"]


@pytest.fixture
def studio(tmp_path: Path) -> Studio:
    return Studio(CostLedger(tmp_path / "costs.json"))


# --- only plain shapes and motion -----------------------------------------------------------


def test_plain_shapes_and_motion_are_fine() -> None:
    svg = (
        '<defs><linearGradient id="sky"><stop offset="0" stop-color="#FFB020"/></linearGradient>'
        '</defs><g id="drop"><path class="dots" d="M0 0 H9"/><text class="label">oil &amp; water'
        '</text><rect fill="url(#sky)" width="9" height="9"/></g>'
    )
    timeline = 'for (const n of [1, 2]) show("drop", n);\ntl.to("#drop", {x: 9, duration: 1}, 2);'
    assert find_unsafe_parts(drawing(svg=svg, timeline=timeline)) == []


@pytest.mark.parametrize(
    "svg",
    [
        "<script>1</script>",
        "<foreignObject/>",
        "<style>a{}</style>",
        '<image href="a.png"/>',
        '<g onload="go()"/>',
        '<rect fill="url(https://a.b/c)"/>',
        '<rect style="fill:url(//a.b/c)"/>',
        "<g>",
    ],
)
def test_anything_but_plain_shapes_is_turned_down(svg: str) -> None:
    assert find_unsafe_parts(drawing(svg=svg))


@pytest.mark.parametrize(
    "timeline",
    [
        'fetch("x");',
        "window.x = 1;",
        'el("a").ownerDocument;',
        "setTimeout(f, 1);",
        "Math.random();",
        'tl.to("a", {repeat: -1}, 0);',
        "</script>",
        "while (true) {}",
        '"\\x66etch";',
    ],
)
def test_anything_but_plain_motion_is_turned_down(timeline: str) -> None:
    assert find_unsafe_parts(drawing(timeline=timeline))


# --- drawing, looking and fixing --------------------------------------------------------------


def test_opus_looks_at_its_drawing_and_the_better_one_is_kept(studio: Studio) -> None:
    artist = FakeArtist([drawing("first"), drawing("better", problems=["No label."])])
    assert studio.draw(artist) == drawing("better", problems=["No label."])
    assert artist.image_counts == [0, FRAMES_TO_LOOK_AT]
    assert "0.45 spins" in artist.texts[0]
    assert "Water pushes the blades round." in artist.texts[0]
    assert "<last_drawing>" not in artist.texts[0]
    assert drawing("first").svg in artist.texts[1]
    assert studio.ledger.total_usd() == pytest.approx(2 * CALL_COST_USD)
    assert studio.lines == ["Drew a diagram: better idea"]


def test_a_drawing_with_nothing_to_fix_is_kept(studio: Studio) -> None:
    assert studio.draw(FakeArtist([drawing("first"), NOTHING_TO_FIX])) == drawing("first")


def test_motion_that_cant_run_is_told_to_opus_and_fixed_once_more(studio: Studio) -> None:
    artist = FakeArtist([drawing("first"), drawing("second"), drawing("third")])
    assert studio.draw(artist, FakeRenderer(broken='"first"')) == drawing("third")
    assert "nothing in the svg is called drop" in artist.texts[1]


def test_a_better_drawing_that_doesnt_work_leaves_the_first(studio: Studio) -> None:
    artist = FakeArtist([drawing("first"), drawing("second")])
    assert studio.draw(artist, FakeRenderer(failing='"second"')) == drawing("first")


def test_an_unsafe_drawing_is_never_rendered_and_three_of_them_are_given_up_on(
    studio: Studio,
) -> None:
    artist = FakeArtist([drawing(timeline="fetch(1);") for _ in range(3)])
    outcome = studio.draw(artist)
    assert isinstance(outcome, NoDiagram)
    assert not outcome.worth_trying_later
    assert artist.image_counts == [0, 0, 0]
    assert "may not use 'fetch'" in artist.texts[2]


def test_when_opus_cant_look_the_first_drawing_is_kept(studio: Studio) -> None:
    busy = LLMCallError("video_draw_diagram", "timeout", "slow")
    assert studio.draw(FakeArtist([drawing("first"), busy])) == drawing("first")


def test_when_opus_cant_draw_retry_may_try_again(studio: Studio) -> None:
    outcome = studio.draw(FakeArtist([LLMCallError("video_draw_diagram", "timeout", "slow")]))
    assert isinstance(outcome, NoDiagram)
    assert outcome.worth_trying_later
    assert studio.ledger.total_usd() == pytest.approx(CALL_COST_USD)


def test_no_room_under_the_cost_limit_draws_nothing(studio: Studio) -> None:
    artist = FakeArtist([])
    outcome = studio.draw(artist, limit=0.1)
    assert isinstance(outcome, NoDiagram)
    assert outcome.worth_trying_later
    assert artist.texts == []


def test_a_refused_key_fails_the_step(studio: Studio) -> None:
    refused = LLMCallError("video_draw_diagram", "credits", "no credit")
    with pytest.raises(VideoStepError, match="out of credit"):
        studio.draw(FakeArtist([refused]))


def test_a_stop_ends_the_drawing(studio: Studio) -> None:
    with pytest.raises(VideoStoppedError):
        studio.draw(FakeArtist([drawing()]), should_stop=lambda: True)


def test_every_card_gets_its_own_diagram_and_every_call_is_counted(studio: Studio) -> None:
    artist = FakeArtist([drawing() for _ in range(6)])
    studio.draw(artist, requests=[request("pipe"), request("coil"), request("blades")])
    assert sorted(studio.kept) == ["blades", "coil", "pipe"]
    saved = json.loads(Path(studio.ledger._path).read_text())
    assert len(saved) == 6


# --- matching the video's other diagrams --------------------------------------------------------


def test_each_diagram_is_given_the_ones_drawn_before_it(studio: Studio) -> None:
    artist = FakeArtist([drawing("pipe"), NOTHING_TO_FIX, drawing("coil"), drawing("coil2")])
    studio.draw(artist, requests=[request("pipe"), request("coil")])
    assert drawing("pipe").svg not in artist.texts[0]
    assert (
        "<still_to_be_drawn>Water pushes the blades round.</still_to_be_drawn>" in artist.texts[0]
    )
    for text in artist.texts[2:]:  # its first drawing, and the look at its frames
        assert "<diagram shown='before this one'>" in text
        assert drawing("pipe").svg in text
        assert "<still_to_be_drawn>" not in text


def test_a_diagram_saved_by_an_earlier_try_is_matched_too(studio: Studio) -> None:
    artist = FakeArtist([drawing("pipe"), NOTHING_TO_FIX])
    studio.draw(artist, already_drawn={"blades": drawing("saved")})
    assert "<diagram shown='after this one'>" in artist.texts[0]
    assert drawing("saved").svg in artist.texts[0]


def test_the_only_diagram_of_a_video_hears_of_no_others(studio: Studio) -> None:
    artist = FakeArtist([drawing(), NOTHING_TO_FIX])
    studio.draw(artist)
    assert "<other_diagrams>" not in artist.texts[0]


def test_a_card_without_a_diagram_doesnt_stop_the_next(studio: Studio) -> None:
    slow = LLMCallError("video_draw_diagram", "timeout", "slow")
    studio.draw(
        FakeArtist([slow, drawing("coil"), NOTHING_TO_FIX]),
        requests=[request("pipe"), request("coil")],
    )
    assert isinstance(studio.kept["pipe"], NoDiagram)
    assert studio.kept["coil"] == drawing("coil")


def test_a_refused_key_ends_it_before_the_next_paid_drawing(studio: Studio) -> None:
    artist = FakeArtist([LLMCallError("video_draw_diagram", "credits", "no credit")])
    with pytest.raises(VideoStepError):
        studio.draw(artist, requests=[request("pipe"), request("coil")])
    assert len(artist.texts) == 1
