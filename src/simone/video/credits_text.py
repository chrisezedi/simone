"""The video's credits: ``credits.txt`` next to the MP4, and the same credits stored as data.

One line per frame. A real photo gets its title, creator, licence and version, source page, and
"Cropped and zoomed from the original" (CC's recommended attribution; the title is required for
licences 3.0 and older). An AI picture is marked with the model that made it. Then Openverse's
"not endorsed" line (its terms) when any photo came from it, and the voice line.
"""

from collections.abc import Sequence

from simone.video.frame_pictures import FramePicture, PhotoCredit

LICENCE_NAMES = {"by": "CC BY", "cc0": "CC0", "pdm": "Public Domain Mark"}
OPENVERSE_LINE = "Photos found via Openverse; this video is not endorsed or certified by Openverse."


def licence_name(credit: PhotoCredit) -> str:
    """E.g. "CC BY 2.0", "CC0 1.0", "Public Domain Mark 1.0"."""
    name = LICENCE_NAMES.get(credit.license, credit.license.upper())
    return f"{name} {credit.license_version}" if credit.license_version else name


def _frame_line(picture: FramePicture) -> str:
    credit = picture.credit
    if credit is None:
        return f"Frame {picture.frame_number}: AI-generated image ({picture.ai_model})."
    title = credit.title or "Untitled"
    creator = credit.creator or "an unknown creator"
    licence = licence_name(credit)
    if credit.license_url:
        licence = f"{licence} ({credit.license_url})"
    source = f" Source: {credit.source_page}." if credit.source_page else ""
    return (
        f'Frame {picture.frame_number}: "{title}" by {creator}, {licence}.{source} '
        "Cropped and zoomed from the original."
    )


def write_credits_text(topic: str, pictures: Sequence[FramePicture], *, voice_name: str) -> str:
    """The whole of ``credits.txt``."""
    lines = [f'Credits for "{topic}"', ""]
    lines.extend(_frame_line(picture) for picture in pictures)
    lines.append("")
    if any(picture.credit is not None for picture in pictures):
        lines.append(OPENVERSE_LINE)
    lines.append(f"Voice: AI narration ({voice_name}).")
    return "\n".join(lines) + "\n"


def credits_as_data(pictures: Sequence[FramePicture]) -> list[object]:
    """The credits as stored on the video row, one entry per frame."""
    entries: list[object] = []
    for picture in pictures:
        credit = picture.credit
        entries.append(
            {
                "frame": picture.frame_number,
                "kind": picture.kind,
                "title": credit.title if credit else None,
                "creator": credit.creator if credit else None,
                "creator_url": credit.creator_url if credit else None,
                "license": licence_name(credit) if credit else None,
                "license_url": credit.license_url if credit else None,
                "source_page": credit.source_page if credit else None,
                "ai_model": picture.ai_model,
            }
        )
    return entries
