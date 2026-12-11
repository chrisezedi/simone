"""The real-clip sources: Commons videos under the photo licence rules with a three-still
preview, Pexels videos, and the ffmpeg conversion to the card's MP4."""

import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from simone.video.cards.real_clip_sources import (
    CommonsClipSource,
    RealClipSourceUnavailableError,
    convert_to_card_mp4,
    join_stills_side_by_side,
)
from simone.video.wikimedia_client import (
    CommonsFile,
    CommonsVideo,
    DownloadedFile,
    WikimediaUnavailableError,
)


def commons_video(title: str, licence: str = "CC0", seconds: float = 10.0) -> CommonsVideo:
    file = CommonsFile(
        title=title,
        page_url=f"https://commons.wikimedia.org/wiki/{title}",
        picture_url="https://thumb/still.jpg",
        width=1920,
        height=1080,
        mime="video/webm",
        artist="Jane Doe",
        licence_name=licence,
        licence_url=None,
        restrictions="",
        categories=[],
        date_taken=None,
        is_logo=False,
        description="A tabby cat on a sofa.",
    )
    return CommonsVideo(
        file=file,
        seconds=seconds,
        download_url="https://upload/cat.720p.vp9.webm",
        still_url_pattern="https://thumb/500px-seek%3D{second}-cat.webm.jpg",
    )


@dataclass
class FakeCommons:
    videos: list[CommonsVideo] = field(default_factory=list)
    busy: bool = False
    stills: list[str] = field(default_factory=list)

    def videos_of(self, search_words: str) -> list[CommonsVideo]:
        if self.busy:
            raise WikimediaUnavailableError("too busy")
        return self.videos

    def download_photo(self, url: str) -> DownloadedFile | None:
        self.stills.append(url)
        return DownloadedFile(data=url.encode(), content_type="image/jpeg")

    def download_video(self, url: str) -> bytes | None:
        return b"webm"


def source(commons: FakeCommons, converted: list[bytes] | None = None) -> CommonsClipSource:
    def to_mp4(data: bytes, path: Path) -> bool:
        if converted is not None:
            converted.append(data)
        path.write_bytes(b"mp4")
        return True

    return CommonsClipSource(
        commons,
        to_mp4=to_mp4,
        join_stills=lambda stills: b"|".join(stills),
    )


def test_commons_clips_follow_the_photo_licence_rules() -> None:
    commons = FakeCommons(
        videos=[commons_video("File:Cat.webm"), commons_video("File:SA.webm", "CC BY-SA 4.0")]
    )
    clips = source(commons).search_clips("cat sofa")
    assert [clip.key for clip in clips] == ["File:Cat.webm"]
    [clip] = clips
    assert clip.description == "Cat — A tabby cat on a sofa."
    assert clip.credit.commons_file == "File:Cat.webm" and clip.credit.creator == "Jane Doe"


def test_the_preview_is_three_stills_through_the_clip() -> None:
    commons = FakeCommons(videos=[commons_video("File:Cat.webm", seconds=10.0)])
    clips_source = source(commons)
    [clip] = clips_source.search_clips("cat")
    assert clips_source.preview(clip) is not None
    assert commons.stills == [
        "https://thumb/500px-seek%3D1-cat.webm.jpg",
        "https://thumb/500px-seek%3D5-cat.webm.jpg",
        "https://thumb/500px-seek%3D8-cat.webm.jpg",
    ]


def test_the_picked_clip_is_converted_to_mp4(tmp_path: Path) -> None:
    converted: list[bytes] = []
    commons = FakeCommons(videos=[commons_video("File:Cat.webm")])
    clips_source = source(commons, converted)
    [clip] = clips_source.search_clips("cat")
    assert clips_source.save_mp4(clip, tmp_path / "card.mp4")
    assert converted == [b"webm"] and (tmp_path / "card.mp4").exists()


def test_commons_staying_busy_makes_the_source_unavailable() -> None:
    with pytest.raises(RealClipSourceUnavailableError):
        source(FakeCommons(busy=True)).search_clips("cat")


def test_ffmpeg_makes_a_silent_h264_mp4_cut_to_twenty_seconds(tmp_path: Path) -> None:
    made = tmp_path / "source.webm"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=24",
         "-f", "lavfi", "-i", "sine", "-t", "25", "-c:v", "libvpx-vp9", "-deadline", "realtime",
         "-c:a", "libopus", str(made)],
        check=True,
    )  # fmt: skip
    out = tmp_path / "card.mp4"
    assert convert_to_card_mp4(made.read_bytes(), out)
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,codec_type:format=duration",
         "-of", "csv=p=0", str(out)],
        check=True, capture_output=True, text=True,
    ).stdout  # fmt: skip
    assert "h264" in probe and "audio" not in probe and "opus" not in probe
    assert float(probe.strip().splitlines()[-1]) == pytest.approx(20.0, abs=0.2)


def test_three_stills_are_joined_into_one_strip() -> None:
    still = subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:size=500x281", "-frames:v", "1",
         "-f", "image2pipe", "-c:v", "mjpeg", "pipe:1"],
        check=True, capture_output=True,
    ).stdout  # fmt: skip
    strip = join_stills_side_by_side([still, still, still])
    assert strip is not None and strip.startswith(b"\xff\xd8")
