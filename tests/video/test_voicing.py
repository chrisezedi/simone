"""Step 2, voicing: one call, checked before it is saved, plain reasons when it fails."""

from dataclasses import dataclass, field
from pathlib import Path

import pytest

from simone.config import VIDEO_VOICE, VideoVoice
from simone.tracing import NoopRunSpan
from simone.video.media_checks import ProbedMedia, ProbedStream
from simone.video.openrouter_media_client import MediaCallError
from simone.video.video_steps import VideoStepError
from simone.video.video_working_folder import VideoWorkingFolder
from simone.video.voicing import saved_voice_seconds, voice_the_script

NARRATION = "x" * 160  # about 10 s at a typical pace


def fake_probe(path: Path) -> ProbedMedia | None:
    """The fake audio's bytes are its length in seconds."""
    try:
        seconds = float(path.read_bytes())
    except (OSError, ValueError):
        return None
    stream = ProbedStream(codec_type="audio", codec_name="mp3")
    return ProbedMedia(format_name="mp3", duration_seconds=seconds, streams=[stream])


@dataclass
class FakeNarrator:
    audio: bytes | MediaCallError
    texts: list[str] = field(default_factory=list)

    def speak(self, text: str, voice: VideoVoice) -> bytes:
        self.texts.append(text)
        if isinstance(self.audio, MediaCallError):
            raise self.audio
        return self.audio


def voice(folder: VideoWorkingFolder, narrator: FakeNarrator) -> float:
    return voice_the_script(
        NARRATION,
        folder,
        narrator=narrator,
        voice=VIDEO_VOICE,
        probe=fake_probe,
        trace=NoopRunSpan(),
    )


@pytest.fixture
def folder(tmp_path: Path) -> VideoWorkingFolder:
    return VideoWorkingFolder(tmp_path / "b_1")


def test_the_whole_script_is_voiced_once_and_saved(folder: VideoWorkingFolder) -> None:
    narrator = FakeNarrator(b"10.2")
    assert voice(folder, narrator) == 10.2
    assert narrator.texts == [NARRATION]
    assert folder.voice_path.read_bytes() == b"10.2"
    assert saved_voice_seconds(NARRATION, folder, fake_probe) == 10.2


def test_an_implausible_length_is_thrown_away_and_named(folder: VideoWorkingFolder) -> None:
    with pytest.raises(VideoStepError) as caught:
        voice(folder, FakeNarrator(b"1.0"))
    assert caught.value.reason == (
        "Couldn't voice the script: the audio was 1 s long, expected about 10 s"
    )
    assert caught.value.file == folder.voice_path
    assert not folder.voice_path.exists()
    assert list(folder.root.iterdir()) == []


def test_a_refusal_fails_plainly(folder: VideoWorkingFolder) -> None:
    with pytest.raises(VideoStepError) as caught:
        voice(folder, FakeNarrator(MediaCallError("bad_request", "too long", 400)))
    assert caught.value.reason.startswith("Couldn't voice the script: the voice service refused")


def test_no_saved_voice(folder: VideoWorkingFolder) -> None:
    assert saved_voice_seconds(NARRATION, folder, fake_probe) is None
