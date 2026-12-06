"""The HyperFrames page the video is rendered from: moving pictures, the audio and captions.

- Each frame is a full-screen picture (``object-fit: cover``) cropped around its focal point,
  pushing in or drifting slowly (``picture_motion``).
- The audio is the mixed voice and music (``audio_mix``), or the plain voice when there is no
  mix.
- Captions (``captions``), only when the timing is exact: each group is a timed ``.clip`` that
  starts with its first word, so HyperFrames itself keeps it hidden before then; inside it every
  word is hidden by CSS until a ``tl.set`` shows it at its own time, and the spoken word is
  scaled up briefly. Heavy Inter (900, bundled with HyperFrames), white with a dark outline,
  numbers and names in one accent colour.

The page follows HyperFrames' composition contract (checked by the hand-run experiment): a
``#root`` with ``data-composition-id="main"``, each frame a ``.clip`` with ``data-start`` and
``data-duration``, the audio as a ``.clip``, and a paused GSAP timeline registered on
``window.__timelines["main"]``. GSAP loads from its CDN at render time.
"""

import html
import shutil
from collections.abc import Sequence
from pathlib import Path

from simone.video.captions import HIGHLIGHT_SCALE, CaptionGroup
from simone.video.frame_pictures import FramePicture
from simone.video.frame_timing import FrameTimings
from simone.video.picture_motion import motion_for_frame
from simone.video.video_working_folder import VideoWorkingFolder, save_text_in_one_piece

WIDTH, HEIGHT = 1080, 1920
GSAP_URL = "https://cdn.jsdelivr.net/npm/gsap@3.15.0/dist/gsap.min.js"
VOICE_FILE_NAME = "voice.mp3"
ACCENT_COLOUR = "#FFD23F"
SAFE_BOX_LEFT_PX, SAFE_BOX_WIDTH_PX = 120, 768  # x 120-888
LOW_CAPTIONS_BOTTOM_PX = 720  # just above the safe box's bottom edge (y 1248)
HIGH_CAPTIONS_TOP_PX = 340  # just below its top edge (y 288)

STYLES = f"""
      * {{ margin: 0; padding: 0; box-sizing: border-box; }}
      html, body {{ width: {WIDTH}px; height: {HEIGHT}px; overflow: hidden; background: #000; }}
      #root {{ position: relative; width: 100%; height: 100%; }}
      .picture {{ position: absolute; inset: 0; overflow: hidden; }}
      .picture-img {{ position: absolute; left: 0; top: 0; width: {WIDTH}px; height: {HEIGHT}px;
        object-fit: cover; }}
      .caption-group {{ position: absolute; left: {SAFE_BOX_LEFT_PX}px; \
width: {SAFE_BOX_WIDTH_PX}px; z-index: 10;
        text-align: center; overflow: visible; font-family: "Inter", sans-serif;
        font-weight: 900; line-height: 1.12; color: #fff; }}
      .caption-low {{ bottom: {LOW_CAPTIONS_BOTTOM_PX}px; }}
      .caption-high {{ top: {HIGH_CAPTIONS_TOP_PX}px; }}
      .caption-word {{ display: inline-block; opacity: 0; transform-origin: 50% 70%;
        margin: 0 0.1em;
        -webkit-text-stroke: 0.09em #111; paint-order: stroke fill;
        text-shadow: 0 0.05em 0.25em rgba(0, 0, 0, 0.6); }}
      .caption-emphasis {{ color: {ACCENT_COLOUR}; }}
"""


def _percent(share: float) -> str:
    return f"{share * 100:.1f}%"


def _frame_markup(picture: FramePicture, start: float, duration: float) -> str:
    focal = f"{_percent(picture.focal_x)} {_percent(picture.focal_y)}"
    frame_id = f"f{picture.frame_number}"
    source = html.escape(f"assets/{picture.file_name}", quote=True)
    return (
        f'      <div id="{frame_id}" class="clip picture" data-start="{start}" '
        f'data-duration="{duration}" data-track-index="1">'
        f'<img id="{frame_id}-img" class="picture-img" src="{source}" alt="" '
        f'style="object-position: {focal}; transform-origin: {focal}" /></div>'
    )


def _motion_tween(picture: FramePicture, start: float, duration: float) -> str:
    """One tween for the frame's push-in or drift (``picture_motion``)."""
    motion = motion_for_frame(picture, duration)
    origin = f"{_percent(motion.origin_x)} {_percent(motion.origin_y)}"
    return (
        f'      tl.fromTo("#f{picture.frame_number}-img", '
        f"{{scale: {motion.scale_from}, x: {motion.x_from_px}}}, "
        f"{{scale: {motion.scale_to}, x: {motion.x_to_px}, duration: {duration}, "
        f'ease: "{motion.ease}", transformOrigin: "{origin}"}}, {start});'
    )


def _seconds(value: float) -> str:
    return f"{round(value, 3):g}"


def _caption_markup(group_number: int, group: CaptionGroup) -> str:
    group_id = f"c{group_number}"
    spans = " ".join(
        f'<span id="{group_id}-w{index}" class="caption-word'
        f'{" caption-emphasis" if word.emphasis else ""}">{html.escape(word.text)}</span>'
        for index, word in enumerate(group.words, start=1)
    )
    duration = _seconds(group.hide_at - group.show_at)
    return (
        f'      <div id="{group_id}" class="clip caption-group caption-{group.placement}" '
        f'data-start="{_seconds(group.show_at)}" data-duration="{duration}" '
        f'data-track-index="3" style="font-size: {group.font_px}px">{spans}</div>'
    )


def _caption_tweens(group_number: int, group: CaptionGroup) -> list[str]:
    """Each word shown at its own time (never before it is spoken), then highlighted until the
    next word shows."""
    lines: list[str] = []
    for index, word in enumerate(group.words, start=1):
        selector = f"#c{group_number}-w{index}"
        shown, settled = _seconds(word.show_at), _seconds(word.highlight_until)
        lines.append(f'      tl.set("{selector}", {{opacity: 1}}, {shown});')
        lines.append(
            f'      tl.to("{selector}", {{scale: {HIGHLIGHT_SCALE}, duration: 0.08, '
            f'ease: "power2.out"}}, {shown});'
        )
        lines.append(
            f'      tl.to("{selector}", {{scale: 1.0, duration: 0.12, ease: "power2.out"}}, '
            f"{settled});"
        )
    return lines


def build_render_page(
    pictures: Sequence[FramePicture],
    timings: FrameTimings,
    *,
    captions: Sequence[CaptionGroup] = (),
    audio_file_name: str = VOICE_FILE_NAME,
) -> str:
    """The whole ``index.html``. ``pictures`` and ``timings.frames`` are in frame order."""
    markups: list[str] = []
    tweens: list[str] = []
    for picture, frame_time in zip(pictures, timings.frames, strict=True):
        markups.append(_frame_markup(picture, frame_time.start, frame_time.duration))
        tweens.append(_motion_tween(picture, frame_time.start, frame_time.duration))
    for group_number, group in enumerate(captions, start=1):
        markups.append(_caption_markup(group_number, group))
        tweens.extend(_caption_tweens(group_number, group))
    markup_lines = "\n".join(markups)
    tween_lines = "\n".join(tweens)
    return f"""<!doctype html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width={WIDTH}, height={HEIGHT}" />
    <script src="{GSAP_URL}"></script>
    <style>{STYLES}    </style>
  </head>
  <body>
    <div id="root" data-composition-id="main" data-start="0" \
data-duration="{timings.total_seconds}" data-width="{WIDTH}" data-height="{HEIGHT}">
{markup_lines}
      <audio id="voice" class="clip" data-start="0" data-track-index="2" data-volume="1" \
src="assets/{audio_file_name}"></audio>
    </div>
    <script>
      const tl = gsap.timeline({{ paused: true }});
{tween_lines}
      window.__timelines["main"] = tl;
      tl.seek(0);
    </script>
  </body>
</html>
"""


def prepare_render_project(
    folder: VideoWorkingFolder,
    pictures: Sequence[FramePicture],
    timings: FrameTimings,
    *,
    captions: Sequence[CaptionGroup] = (),
    audio_path: Path | None = None,
) -> Path:
    """Lay out the HyperFrames project in ``render/``: the pictures and the audio (the mix, or
    the voice when ``audio_path`` is ``None``) in ``assets/``, and ``index.html``. Rebuilt on
    every render, from the saved pictures, audio, timings and captions."""
    audio_source = audio_path or folder.voice_path
    assets = folder.render_dir / "assets"
    shutil.rmtree(assets, ignore_errors=True)
    assets.mkdir(parents=True)
    for picture in pictures:
        shutil.copyfile(folder.pictures_dir / picture.file_name, assets / picture.file_name)
    shutil.copyfile(audio_source, assets / audio_source.name)
    page = build_render_page(
        pictures, timings, captions=captions, audio_file_name=audio_source.name
    )
    save_text_in_one_piece(folder.render_dir / "index.html", page)
    return folder.render_dir
