"""The script's frames, as the video agent films them."""

from dataclasses import dataclass

from agents.scriptwriter.script_form import ScriptForm


@dataclass(frozen=True)
class FilmFrame:
    number: int  # 1-based, as the owner sees it
    voiceover: str  # the exact words spoken in this frame
    scene: str  # what the scriptwriter said the viewer sees


def frames_to_film(script: ScriptForm) -> list[FilmFrame]:
    return [
        FilmFrame(number=index, voiceover=frame.voiceover, scene=frame.scene)
        for index, frame in enumerate(script.frames, start=1)
    ]


def narration_of(frames: list[FilmFrame]) -> str:
    """What the narrator says: every frame's voiceover, joined with spaces."""
    return " ".join(frame.voiceover.strip() for frame in frames if frame.voiceover.strip())
