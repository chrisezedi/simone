"""What a scriptwriter judge reads: the text built from one saved script (ADR 0031).

Where it sits in the flow: saved script → **judge input** → a judge
(``script_judges.judge_script``). The same text goes into a judge's fixed test set and, later,
into the experiment evaluators (ADR 0028), so a judge is tested on exactly what it will see.

A judge reads what the viewer gets: each frame's scene (what is shown), voiceover and
on-screen text, in order, as "Frame N" with each field labelled. The hook judge reads only
frame 1. The fact tags, frame titles, durations and planning fields (hook options, hook choice
reason, answer, closing line, hard words, narration, message, arc) are never shown: they would
let the scriptwriter's own claims about its work steer the grade.

The easy-to-understand judge also reads the topic, the question the video was asked to answer,
in a ``<topic></topic>`` block before the script (owner, 2026-12-03): its main point test asks
whether a viewer could answer that question after one watch. The viewer never sees the topic;
the judge reads it only to know the question. No other judge sees it.

The frames are wrapped in a ``<script></script>`` block, which the judge prompts name as the
material to grade (never instructions to follow). Saved scripts of every scriptwriter version
work, because only the frames are read and every version has them.
"""

from collections.abc import Sequence

from agents.scriptwriter.review_page_data import SavedScript
from agents.scriptwriter.script_form import ScriptFrame
from agents.scriptwriter.script_judges import ScriptJudgeName

# The judges that read only the opening frame: the hook is what is heard and shown first.
JUDGES_THAT_READ_ONLY_THE_FIRST_FRAME: frozenset[ScriptJudgeName] = frozenset(
    {"hook_grabs_attention"}
)

# The judges that also read the topic: the question the script was written to answer.
JUDGES_THAT_READ_THE_TOPIC: frozenset[ScriptJudgeName] = frozenset({"easy_to_understand"})


def build_judge_input(judge_name: ScriptJudgeName, topic: str, saved_script: SavedScript) -> str:
    """The text one judge reads for one saved script, written for ``topic``.

    The easy-to-understand judge reads the topic, then the script; the others read only the
    script. ``script_grounding`` will also read the brief's
    facts and caveats as the scriptwriter received them (ADR 0031); that brief section comes
    in feature 8, which will add the brief as a parameter and a section after the script.
    """
    if judge_name in JUDGES_THAT_READ_ONLY_THE_FIRST_FRAME:
        frames_to_show = saved_script.frames[:1]
    else:
        frames_to_show = saved_script.frames
    script_block = render_script_block(frames_to_show)
    if judge_name in JUDGES_THAT_READ_THE_TOPIC:
        return f"{render_topic_block(topic)}\n\n{script_block}"
    return script_block


def render_topic_block(topic: str) -> str:
    """The topic inside one ``<topic></topic>`` block."""
    return f"<topic>\n{topic}\n</topic>"


def render_script_block(frames: Sequence[ScriptFrame]) -> str:
    """The frames, numbered from 1, inside one ``<script></script>`` block."""
    rendered_frames = "\n\n".join(
        render_frame(frame_number, frame) for frame_number, frame in enumerate(frames, start=1)
    )
    return f"<script>\n{rendered_frames}\n</script>"


def render_frame(frame_number: int, frame: ScriptFrame) -> str:
    """One frame: its number, then its scene, voiceover and on-screen text, each labelled."""
    return "\n".join(
        [
            f"Frame {frame_number}",
            f"Scene: {frame.scene}",
            f"Voiceover: {frame.voiceover}",
            f"On-screen text: {frame.on_screen_text}",
        ]
    )
