"""Drawing the animated diagrams: for each card that explains something no camera could film
(its ``hidden_process``), Opus designs and draws a diagram that moves in time with the voice, looks
at frames of it, and fixes what it sees. Owner, 2026-12-21: real photos for things, diagrams for
processes; AI video kept getting the science and the layout wrong.

Where it sits in the flow: card plan → finding pictures (**the diagrams first**, then clips and
photos for the other cards) → arrows → page.

For each card:
1. Opus gets the whole script, the card's words with the second each is said, and what the viewer
   must understand, and answers with SVG shapes and their motion (``diagram_page``);
2. code checks it holds only plain shapes and motion, and renders the card alone with HyperFrames;
3. Opus sees frames of it, with any problem the code found, and sends a better drawing (or says
   nothing is worth fixing). The better one is rendered too, to be sure it works;
4. a better drawing that doesn't work leaves the first one; a card with no drawing that works
   after three tries goes on to a real photo like any other.

The diagrams of a video are drawn one after another, each with the finished ones to look at, so a
thing that is in two of them keeps its colour, shape and place. Drawn at the same time (until
2026-12-21), the same layer was yellow in one and dark blue in the next. Each takes about 3 minutes.
"""

import base64
import logging
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from agents.video.cards.diagram_page import (
    DIAGRAM_HEIGHT_PX,
    DIAGRAM_LEFT_PX,
    DIAGRAM_TOP_PX,
    DIAGRAM_WIDTH_PX,
    DiagramDrawing,
    find_unsafe_parts,
)
from agents.video.cards.photo_picking import FAILS_EVERY_PICK, PhotoPicker
from agents.video.hyperframes_render import LOG_FILE_NAME, VideoRenderer
from agents.video.video_cost_ledger import (
    IMAGE_AS_CHARACTERS,
    CostLedger,
    CostLimitReachedError,
    worst_case_call_cost_usd,
)
from agents.video.video_steps import VideoStepError, VideoStoppedError
from core.config import VIDEO_OPUS_PRICE
from core.costs import metered
from core.llm.client import MAX_TOKENS, StructuredResult
from core.llm.errors import LLMCallError, StepName
from core.prompt_store import FetchedPrompt

__all__ = [
    "DRAW_DIAGRAM_PROMPT_NAME",
    "DRAW_DIAGRAM_STEP",
    "DiagramFrameTaker",
    "DiagramRequest",
    "NoDiagram",
    "SpokenWord",
    "draw_diagrams",
    "take_diagram_frames",
]

logger = logging.getLogger(__name__)

DRAW_DIAGRAM_PROMPT_NAME = "video/draw_diagram"
DRAW_DIAGRAM_STEP: StepName = "video_draw_diagram"
MOST_DRAWINGS = 3  # the first, the better one, and one more only when the first didn't work
FRAMES_TO_LOOK_AT = 12
FRAME_WIDTH_PX = 540
# What the page template's drawDiagram prints when a drawing's motion can't run.
MOTION_PROBLEM = re.compile(r"DIAGRAM PROBLEM: ([^\n]{1,300})")


@dataclass(frozen=True)
class SpokenWord:
    text: str
    second: float  # from when the card appears


@dataclass(frozen=True)
class DiagramRequest:
    """A card to draw a diagram for."""

    card_id: str
    hidden_process: str  # what the viewer must understand
    whole_script: str
    words: list[SpokenWord]
    card_seconds: float


@dataclass(frozen=True)
class OtherDiagrams:
    """The video's other diagrams, for one that must match them."""

    before: list[DiagramDrawing] = field(default_factory=list)  # shown earlier in the video
    after: list[DiagramDrawing] = field(default_factory=list)
    still_to_draw: list[str] = field(default_factory=list)  # what each will explain


@dataclass(frozen=True)
class NoDiagram:
    """A card with no working diagram, and why. ``worth_trying_later``: a service problem, so
    Retry may try again."""

    why: str
    worth_trying_later: bool = False


class DiagramFrameTaker(Protocol):
    """Frames of a rendered diagram at ``seconds``, cut to its card (JPEGs, in order);
    ``None`` when the video can't be read."""

    def __call__(self, video_path: Path, seconds: Sequence[float]) -> list[bytes] | None: ...


# Lays out a HyperFrames project that shows one diagram alone, for so many seconds.
DiagramProjectBuilder = Callable[[Path, DiagramDrawing, float], None]


class DiagramProgress(Protocol):
    def picture_made(self, line: str) -> None: ...


def take_diagram_frames(video_path: Path, seconds: Sequence[float]) -> list[bytes] | None:
    """The frames with ffmpeg; ``None`` when ffmpeg fails."""
    crop = f"crop={DIAGRAM_WIDTH_PX}:{DIAGRAM_HEIGHT_PX}:{DIAGRAM_LEFT_PX}:{DIAGRAM_TOP_PX}"
    frames: list[bytes] = []
    for second in seconds:
        try:
            done = subprocess.run(
                ["ffmpeg", "-v", "error", "-ss", f"{second:.2f}", "-i", str(video_path),
                 "-vf", f"{crop},scale={FRAME_WIDTH_PX}:-2", "-frames:v", "1",
                 "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "3", "pipe:1"],
                capture_output=True, check=True, timeout=30, stdin=subprocess.DEVNULL,
            )  # fmt: skip
        except (OSError, subprocess.SubprocessError) as error:
            logger.warning("couldn't take a frame of a diagram: %s", type(error).__name__)
            return None
        if not done.stdout:
            return None
        frames.append(done.stdout)
    return frames


@dataclass(frozen=True)
class _Look:
    """How a drawing turned out: what code found wrong, and frames of it at ``seconds``."""

    problems: list[str]
    seconds: list[float] = field(default_factory=list)
    frames: list[bytes] = field(default_factory=list)


class _CouldntAskError(Exception):
    """Opus couldn't answer this time, or there was no room under the cost limit."""


@dataclass(frozen=True)
class _DiagramArtist:
    """Draws one card's diagram."""

    artist: PhotoPicker
    prompt: FetchedPrompt
    renderer: VideoRenderer
    build_project: DiagramProjectBuilder
    take_frames: DiagramFrameTaker
    ledger: CostLedger
    cost_limit_usd: float
    should_stop: Callable[[], bool]

    def draw(self, request: DiagramRequest, others: OtherDiagrams) -> DiagramDrawing | NoDiagram:
        """The first drawing, then a better one from its frames. The latest drawing that works
        is kept, also when Opus can't answer about it."""
        working: DiagramDrawing | None = None
        try:
            drawing = self.ask(request, others, None, None)
            for drawings_made in range(1, MOST_DRAWINGS + 1):
                if self.should_stop():
                    raise VideoStoppedError
                look = self.look_at(drawing, request.card_seconds)
                if not look.problems:
                    was_looked_at_before = working is not None
                    working = drawing
                    if was_looked_at_before or drawings_made == MOST_DRAWINGS:
                        return drawing
                elif working is not None or drawings_made == MOST_DRAWINGS:
                    logger.info("a diagram for %s didn't work: %s", request.card_id, look.problems)
                    break
                better = self.ask(request, others, drawing, look)
                if not better.svg.strip() and not look.problems:
                    return drawing  # nothing worth fixing
                logger.info("diagram for %s: fixing %s", request.card_id, better.problems)
                drawing = better
        except _CouldntAskError as error:
            return working or NoDiagram(str(error), worth_trying_later=True)
        return working or NoDiagram("the drawing didn't work")

    def look_at(self, drawing: DiagramDrawing, card_seconds: float) -> _Look:
        """Check the drawing in code, then render it and take its frames."""
        unsafe = find_unsafe_parts(drawing)
        if not drawing.svg.strip():
            unsafe.append("The svg is empty.")
        if unsafe:
            return _Look(problems=unsafe)
        folder = Path(tempfile.mkdtemp(prefix="simone-diagram-"))
        try:
            self.build_project(folder, drawing, card_seconds)
            video_path = folder / "diagram.mp4"
            self.renderer.render(folder, video_path, self.should_stop)
            log_path = folder / LOG_FILE_NAME
            log = log_path.read_text(errors="replace") if log_path.exists() else ""
            broken = sorted(set(MOTION_PROBLEM.findall(log)))
            seconds = [
                round(card_seconds * (number + 0.5) / FRAMES_TO_LOOK_AT, 1)
                for number in range(FRAMES_TO_LOOK_AT)
            ]
            frames = self.take_frames(video_path, seconds)
        except VideoStepError as error:
            return _Look(problems=[f"The drawing couldn't be rendered: {error.reason}"])
        finally:
            shutil.rmtree(folder, ignore_errors=True)
        if frames is None:
            return _Look(problems=["The drawing couldn't be rendered.", *broken])
        return _Look(problems=broken, seconds=seconds, frames=frames)

    def ask(
        self,
        request: DiagramRequest,
        others: OtherDiagrams,
        last: DiagramDrawing | None,
        look: _Look | None,
    ) -> DiagramDrawing:
        """One paid drawing: against the cost limit first, and on the ledger after (a failed
        call is paid for too)."""
        text = drawing_request_text(request, others, last, look)
        frames = look.frames if look else []
        try:
            self.ledger.make_sure_there_is_room_for(
                worst_case_usd=worst_case_call_cost_usd(
                    prompt_characters=len(self.prompt.text)
                    + len(text)
                    + IMAGE_AS_CHARACTERS * len(frames),
                    max_tokens=MAX_TOKENS[DRAW_DIAGRAM_STEP],
                    price=VIDEO_OPUS_PRICE,
                ),
                limit_usd=self.cost_limit_usd,
            )
        except CostLimitReachedError:
            raise _CouldntAskError("the cost limit has no room for a diagram") from None
        result: StructuredResult[DiagramDrawing] | None = None
        failure: LLMCallError | None = None
        with metered() as meter:
            try:
                result = self.artist.structured_with_usage(
                    DRAW_DIAGRAM_STEP,
                    system=self.prompt.text,
                    user=text,
                    schema=DiagramDrawing,
                    images=[
                        "data:image/jpeg;base64," + base64.b64encode(frame).decode()
                        for frame in frames
                    ],
                )
            except LLMCallError as error:
                failure = error
        spent = meter.summary()["llm"]
        if spent:
            self.ledger.add_claude_spend(
                "making_pictures",
                result.usage.model if result else None,
                total_usd=spent,
                is_byok=result.usage.is_byok if result else None,
            )
        if result is not None:
            return result.value
        if failure is not None and failure.kind in FAILS_EVERY_PICK:
            raise VideoStepError(
                "making_pictures",
                "Couldn't draw the diagrams: OpenRouter refused the key or is out of credit",
            )
        raise _CouldntAskError("the diagram couldn't be drawn this time")


def other_diagrams_text(others: OtherDiagrams) -> str:
    """The video's other diagrams as Opus reads them; "" when this is the only one."""
    parts: list[str] = []
    for place, drawings in (("before", others.before), ("after", others.after)):
        for one in drawings:
            steps = "\n".join(one.steps)
            parts.append(
                f"<diagram shown='{place} this one'>\n<one_idea>{one.one_idea}</one_idea>\n"
                f"<steps>\n{steps}\n</steps>\n<svg>\n{one.svg}\n</svg>\n</diagram>"
            )
    parts.extend(
        f"<still_to_be_drawn>{hidden_process}</still_to_be_drawn>"
        for hidden_process in others.still_to_draw
    )
    if not parts:
        return ""
    return "\n\n<other_diagrams>\n" + "\n".join(parts) + "\n</other_diagrams>"


def drawing_request_text(
    request: DiagramRequest,
    others: OtherDiagrams,
    last: DiagramDrawing | None,
    look: _Look | None,
) -> str:
    """What Opus reads besides the frames."""
    words = "\n".join(f"{word.second:.2f} {word.text}" for word in request.words)
    text = (
        f"<script>\n{request.whole_script}\n</script>\n\n"
        f"<must_understand>\n{request.hidden_process}\n</must_understand>\n\n"
        f"<lines>\n{words}\n</lines>\n\n<length>{request.card_seconds:.2f}</length>"
        f"{other_diagrams_text(others)}"
    )
    if last is None or look is None:
        return text
    problems = "\n".join(look.problems) or "none"
    seconds = ", ".join(str(second) for second in look.seconds) or "there are none"
    return (
        f"{text}\n\n<last_drawing>\n<svg>\n{last.svg}\n</svg>\n<timeline>\n{last.timeline}\n"
        f"</timeline>\n</last_drawing>\n\n<measured_problems>\n{problems}\n</measured_problems>"
        f"\n\nThe frames are at these seconds, in order: {seconds}"
    )


def draw_diagrams(
    requests: Sequence[DiagramRequest],
    *,
    diagrams_already_drawn: Mapping[str, DiagramDrawing],
    card_ids_in_order: Sequence[str],
    artist: PhotoPicker,
    prompt: FetchedPrompt,
    renderer: VideoRenderer,
    build_project: DiagramProjectBuilder,
    take_frames: DiagramFrameTaker,
    ledger: CostLedger,
    cost_limit_usd: float,
    progress: DiagramProgress,
    keep_outcome: Callable[[str, DiagramDrawing | NoDiagram], None],
    should_stop: Callable[[], bool],
) -> None:
    """A diagram for each request, one after another, each matching the ones drawn before it and
    ``diagrams_already_drawn`` (saved by an earlier try at the video, by card id).
    ``keep_outcome`` is told a card's id and outcome as soon as it is known, so a stop keeps the
    finished ones. A stop, or OpenRouter refusing the key, ends it before the next drawing."""
    diagram_artist = _DiagramArtist(
        artist, prompt, renderer, build_project, take_frames, ledger, cost_limit_usd, should_stop
    )
    drawn = dict(diagrams_already_drawn)
    for position, request in enumerate(requests):
        still_to_draw = [later.hidden_process for later in requests[position + 1 :]]
        others = _other_diagrams(request.card_id, drawn, card_ids_in_order, still_to_draw)
        outcome = diagram_artist.draw(request, others)
        if isinstance(outcome, NoDiagram):
            logger.info("no diagram for %s: %s", request.card_id, outcome.why)
        else:
            drawn[request.card_id] = outcome
            progress.picture_made(f"Drew a diagram: {outcome.one_idea}")
        keep_outcome(request.card_id, outcome)


def _other_diagrams(
    card_id: str,
    drawn: Mapping[str, DiagramDrawing],
    card_ids_in_order: Sequence[str],
    still_to_draw: list[str],
) -> OtherDiagrams:
    """The diagrams drawn so far, split into those shown before and after this card."""
    place = card_ids_in_order.index(card_id)
    before = [drawn[one] for one in card_ids_in_order[:place] if one in drawn]
    after = [drawn[one] for one in card_ids_in_order[place + 1 :] if one in drawn]
    return OtherDiagrams(before, after, still_to_draw)
