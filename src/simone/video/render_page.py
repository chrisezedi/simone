"""The HyperFrames page the video is rendered from: full-screen pictures and the voice.

Each frame is a full-screen picture (``object-fit: cover``) cropped around its focal point, with
a slow zoom towards it; the voice is the audio track. There is no text on screen.

The page follows HyperFrames' composition contract (checked by the hand-run experiment): a
``#root`` with ``data-composition-id="main"``, each frame a ``.clip`` with ``data-start`` and
``data-duration``, the audio as a ``.clip``, and a paused GSAP timeline registered on
``window.__timelines["main"]``. GSAP loads from its CDN at render time.
"""

import html
import shutil
from collections.abc import Sequence
from pathlib import Path

from simone.video.frame_pictures import FramePicture
from simone.video.frame_timing import FrameTimings
from simone.video.video_working_folder import VideoWorkingFolder, save_text_in_one_piece

WIDTH, HEIGHT = 1080, 1920
GSAP_URL = "https://cdn.jsdelivr.net/npm/gsap@3.15.0/dist/gsap.min.js"
ZOOM = 1.08  # how far the slow zoom goes over one frame
VOICE_FILE_NAME = "voice.mp3"

STYLES = f"""
      * {{ margin: 0; padding: 0; box-sizing: border-box; }}
      html, body {{ width: {WIDTH}px; height: {HEIGHT}px; overflow: hidden; background: #000; }}
      #root {{ position: relative; width: 100%; height: 100%; }}
      .picture {{ position: absolute; inset: 0; overflow: hidden; }}
      .picture-img {{ position: absolute; left: 0; top: 0; width: {WIDTH}px; height: {HEIGHT}px;
        object-fit: cover; }}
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


def _zoom_tween(picture: FramePicture, start: float, duration: float) -> str:
    """Zoom in on even frames and out on odd ones, so the movement doesn't feel repeated."""
    zoom_from, zoom_to = (1.0, ZOOM) if picture.frame_number % 2 == 1 else (ZOOM, 1.0)
    return (
        f'      tl.fromTo("#f{picture.frame_number}-img", {{scale: {zoom_from}}}, '
        f'{{scale: {zoom_to}, duration: {duration}, ease: "none"}}, {start});'
    )


def build_render_page(pictures: Sequence[FramePicture], timings: FrameTimings) -> str:
    """The whole ``index.html``. ``pictures`` and ``timings.frames`` are in frame order."""
    markups: list[str] = []
    tweens: list[str] = []
    for picture, frame_time in zip(pictures, timings.frames, strict=True):
        markups.append(_frame_markup(picture, frame_time.start, frame_time.duration))
        tweens.append(_zoom_tween(picture, frame_time.start, frame_time.duration))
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
src="assets/{VOICE_FILE_NAME}"></audio>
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
    folder: VideoWorkingFolder, pictures: Sequence[FramePicture], timings: FrameTimings
) -> Path:
    """Lay out the HyperFrames project in ``render/``: the pictures and voice in ``assets/``,
    and ``index.html``. Rebuilt on every render, from the saved pictures, voice and timings."""
    assets = folder.render_dir / "assets"
    shutil.rmtree(assets, ignore_errors=True)
    assets.mkdir(parents=True)
    for picture in pictures:
        shutil.copyfile(folder.pictures_dir / picture.file_name, assets / picture.file_name)
    shutil.copyfile(folder.voice_path, assets / VOICE_FILE_NAME)
    save_text_in_one_piece(folder.render_dir / "index.html", build_render_page(pictures, timings))
    return folder.render_dir
