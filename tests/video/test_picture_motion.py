"""Each still's slow motion: a push-in towards its focal point, alternating with a slow drift."""

import pytest

from simone.video.frame_pictures import FramePicture
from simone.video.picture_motion import (
    DRIFT_SCALE,
    PUSH_IN_SCALE,
    WIDTH_PX,
    motion_for_frame,
)


def picture(number: int, focal_x: float = 0.5, focal_y: float = 0.5) -> FramePicture:
    return FramePicture(
        frame_number=number,
        file_name=f"frame-{number:02d}.jpg",
        kind="photo",
        focal_x=focal_x,
        focal_y=focal_y,
        credit=None,
        ai_model=None,
        search_phrases=[],
    )


def test_odd_frames_push_in_towards_the_focal_point_eased_both_ways() -> None:
    motion = motion_for_frame(picture(1, 0.3, 0.7), duration=4.0)
    assert motion.kind == "push_in"
    assert (motion.scale_from, motion.scale_to) == (1.0, PUSH_IN_SCALE)
    assert PUSH_IN_SCALE == 1.08
    assert (motion.origin_x, motion.origin_y) == (0.3, 0.7)
    assert motion.ease == "sine.inOut"
    assert motion.x_from_px == motion.x_to_px == 0.0  # no pan while zooming


def test_even_frames_drift_slowly_without_zooming() -> None:
    motion = motion_for_frame(picture(2), duration=4.0)
    assert motion.kind == "drift"
    assert motion.scale_from == motion.scale_to == DRIFT_SCALE
    assert motion.x_from_px != motion.x_to_px
    speed = abs(motion.x_to_px - motion.x_from_px) / 4.0
    assert speed <= 10.0  # px a second: slow


def test_drifts_alternate_direction() -> None:
    second = motion_for_frame(picture(2), duration=4.0)
    fourth = motion_for_frame(picture(4), duration=4.0)
    assert (second.x_to_px - second.x_from_px) * (fourth.x_to_px - fourth.x_from_px) < 0


@pytest.mark.parametrize("focal_x", [0.0, 0.1, 0.5, 0.9, 1.0])
def test_a_drift_never_shows_the_pictures_edge(focal_x: float) -> None:
    motion = motion_for_frame(picture(2, focal_x=focal_x), duration=20.0)
    room_on_the_left = focal_x * (motion.scale_from - 1) * WIDTH_PX
    room_on_the_right = (1 - focal_x) * (motion.scale_from - 1) * WIDTH_PX
    for x in (motion.x_from_px, motion.x_to_px):
        assert -room_on_the_right - 1e-6 <= x <= room_on_the_left + 1e-6


def test_a_short_frame_zooms_less_so_the_zoom_is_never_fast() -> None:
    motion = motion_for_frame(picture(1), duration=1.0)
    assert motion.scale_to - motion.scale_from <= 0.04 + 1e-9
