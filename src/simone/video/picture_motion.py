"""How each still moves over its frame (Ken Burns), so no picture sits frozen on screen.

- **Odd frames push in** towards the picture's focal point: scale 1.00 -> 1.08, eased in and
  out, with the transform origin at the focal point so the subject stays put as it grows. A
  short frame zooms less (at most 0.04 a second), so a zoom is never fast.
- **Even frames drift**: a slow sideways pan (at most 8 px a second, 48 px in all) at a fixed
  1.06 scale, alternating direction. The pan stays inside the room the scale leaves on each
  side; with the origin at the focal point that room is uneven (none on the left at
  ``focal_x`` 0), so it is worked out per picture.
- Never a zoom and a pan together: a push-in doesn't pan and a drift doesn't zoom.

The render page turns each ``PictureMotion`` into one GSAP tween on the picture's ``<img>``,
which sits inside its frame's timed ``.clip`` (HyperFrames' rule: never move the timed element).
"""

from typing import Literal

from pydantic import BaseModel

from simone.video.frame_pictures import FramePicture

WIDTH_PX = 1080
PUSH_IN_SCALE = 1.08
FASTEST_ZOOM_PER_SECOND = 0.04
DRIFT_SCALE = 1.06
DRIFT_PX_PER_SECOND = 8.0
LONGEST_DRIFT_PX = 48.0
EASE = "sine.inOut"  # eased in and out, like a camera move

MotionKind = Literal["push_in", "drift"]


class PictureMotion(BaseModel):
    kind: MotionKind
    scale_from: float
    scale_to: float
    x_from_px: float
    x_to_px: float
    origin_x: float  # the focal point, 0-1 across the picture
    origin_y: float
    ease: str = EASE


def motion_for_frame(picture: FramePicture, duration: float) -> PictureMotion:
    """The push-in (odd frames) or drift (even frames) for one frame's picture."""
    if picture.frame_number % 2 == 1:
        zoom = min(PUSH_IN_SCALE - 1.0, FASTEST_ZOOM_PER_SECOND * max(duration, 0.0))
        return PictureMotion(
            kind="push_in",
            scale_from=1.0,
            scale_to=round(1.0 + zoom, 4),
            x_from_px=0.0,
            x_to_px=0.0,
            origin_x=picture.focal_x,
            origin_y=picture.focal_y,
        )
    x_from, x_to = _drift_pan(picture.focal_x, duration, leftwards=picture.frame_number % 4 == 2)
    return PictureMotion(
        kind="drift",
        scale_from=DRIFT_SCALE,
        scale_to=DRIFT_SCALE,
        x_from_px=x_from,
        x_to_px=x_to,
        origin_x=picture.focal_x,
        origin_y=picture.focal_y,
    )


def _drift_pan(focal_x: float, duration: float, *, leftwards: bool) -> tuple[float, float]:
    """A pan centred in the room the scale leaves, never wider than that room.

    Scaled from an origin at ``focal_x``, the picture overhangs the frame by
    ``focal_x * (scale - 1) * width`` on the left, which is how far it may move right, and by
    the rest on the right, which is how far it may move left."""
    room_left = focal_x * (DRIFT_SCALE - 1.0) * WIDTH_PX
    room_right = (1.0 - focal_x) * (DRIFT_SCALE - 1.0) * WIDTH_PX
    travel = min(DRIFT_PX_PER_SECOND * max(duration, 0.0), LONGEST_DRIFT_PX, room_left + room_right)
    centre = (room_left - room_right) / 2
    start, end = centre + travel / 2, centre - travel / 2
    if not leftwards:
        start, end = end, start
    return round(start, 2), round(end, 2)
