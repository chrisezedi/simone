"""An animated diagram as the page shows it: the drawing's format, the check that it holds only
plain drawing, and its card and motion on a HyperFrames page.

Opus writes the drawing (``diagram_drawing``): SVG shapes and a few lines of JavaScript that move
them. Both come from a model, so ``find_unsafe_parts`` lets through only a short list of shapes, and
turns down motion that names the network, the page, clocks or endless repeats. That is a list of
words, not a locked room: it catches slips, not someone trying to get round it. The page
template's ``drawDiagram`` gives each drawing its own names and its own part of the timeline, so
two diagrams never share one.
"""

import html
import json
import re
import xml.etree.ElementTree as ElementTree

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "DIAGRAM_CAPTIONS_TOP_PX",
    "DIAGRAM_HEIGHT_PX",
    "DIAGRAM_LEFT_PX",
    "DIAGRAM_TOP_PX",
    "DIAGRAM_WIDTH_PX",
    "DiagramDrawing",
    "diagram_markup",
    "diagram_timeline",
    "find_unsafe_parts",
]

DIAGRAM_LEFT_PX, DIAGRAM_TOP_PX = 70, 200
DIAGRAM_WIDTH_PX, DIAGRAM_HEIGHT_PX = 920, 1040
DIAGRAM_CAPTIONS_TOP_PX = 1310

SAFE_SHAPES = frozenset({
    "g", "rect", "circle", "ellipse", "path", "line", "polygon", "polyline", "text", "tspan",
    "defs", "linearGradient", "radialGradient", "stop", "clipPath",
})  # fmt: skip
_UNSAFE_ATTRIBUTE_VALUE = re.compile(r"://|javascript:|url\(\s*[^#\s]|@import|expression\(", re.I)
_UNSAFE_MOTION = re.compile(
    r"\b(?:fetch|XMLHttpRequest|WebSocket|EventSource|Worker|import|export|require|eval|Function|"
    r"constructor|prototype|__proto__|window|document|ownerDocument|defaultView|getRootNode|globalThis|self|location|"
    r"navigator|localStorage|sessionStorage|cookie|setTimeout|setInterval|setImmediate|"
    r"requestAnimationFrame|Date|performance|random|gsap|while|repeat|onUpdate|onComplete|"
    r"onStart|innerHTML|outerHTML)\b|://|</|<!--|\\[xu]"
)


class DiagramDrawing(BaseModel):
    """One animated diagram, in Opus's strict answer format. No nullable fields: a drawing that
    needs no fixing comes back with ``svg`` and ``timeline`` empty."""

    model_config = ConfigDict(extra="forbid")

    problems: list[str] = Field(
        description="When fixing a drawing: what you saw that is worth fixing; empty if nothing "
        "is, and for a first drawing."
    )
    one_idea: str = Field(description="After this, the viewer knows that...")
    steps: list[str] = Field(description="Each step: 'second: what happens, because of what'.")
    svg: str = Field(description="What goes inside the card's <svg>.")
    timeline: str = Field(description="JavaScript that moves the drawing.")


def find_unsafe_parts(drawing: DiagramDrawing) -> list[str]:
    """Everything in the drawing that isn't a plain shape or plain motion, in plain sentences;
    empty when it may be shown. Markup that can't be read counts too."""
    try:
        root = ElementTree.fromstring(f"<svg>{drawing.svg}</svg>")
    except ElementTree.ParseError as error:
        return [f"The svg can't be read: {error}."]
    problems: list[str] = []
    for element in root.iter():
        if element is not root and element.tag not in SAFE_SHAPES:
            problems.append(f"The svg may not use <{element.tag}>.")
        for name, value in element.attrib.items():
            if name.lower().startswith("on") or name.lower().endswith("href"):
                problems.append(f"The svg may not use the attribute {name}.")
            elif _UNSAFE_ATTRIBUTE_VALUE.search(value):
                problems.append(f"The svg attribute {name} may not hold a link.")
    problems.extend(
        f"The timeline may not use '{word}'."
        for word in sorted({found.group(0) for found in _UNSAFE_MOTION.finditer(drawing.timeline)})
    )
    return problems


def diagram_markup(element_id: str, drawing: DiagramDrawing) -> str:
    """The diagram's tall white card on its saffron block, hidden until its timeline shows it."""
    return (
        f'<div id="{html.escape(element_id)}" class="diagram"><div class="block"></div>'
        f'<div class="panel"><svg viewBox="0 0 {DIAGRAM_WIDTH_PX} {DIAGRAM_HEIGHT_PX}" '
        f'width="{DIAGRAM_WIDTH_PX}" height="{DIAGRAM_HEIGHT_PX}">{drawing.svg}</svg></div></div>'
    )


def diagram_timeline(element_id: str, drawing: DiagramDrawing, start: float) -> str:
    """The line that adds the drawing's motion to the page, from ``start`` (its second 0). The
    motion goes in as text, which the page reads on its own: a slip in it (a missing bracket) is
    then reported, and can't stop the rest of the page."""
    motion_as_text = json.dumps(drawing.timeline).replace("<", "\\u003c")
    return f'drawDiagram("{element_id}", {start:.2f}, {motion_as_text});'
