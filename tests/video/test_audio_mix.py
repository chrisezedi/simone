"""The audio mix: the voice cleaned up, the music ducked under it, the whole at -14 LUFS.

The FFmpeg tests use a few seconds of generated test tones (FFmpeg's own ``sine`` source), so
they need FFmpeg but no real recordings."""

import json
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from simone.tracing import NoopRunSpan
from simone.video.audio_mix import (
    LOUDNESS_NOT_ADJUSTED_NOTE,
    LOUDNESS_TARGET_LUFS,
    MUSIC_BED_DB_UNDER_VOICE,
    AudioMixError,
    FFmpegAudioMixer,
    MixLoudness,
    audio_mix_notes,
    loudnorm_apply_filter,
    mix_filter_graph,
    mix_the_audio,
    mix_the_voice_alone,
    music_gain_db,
    read_loudnorm_report,
    saved_audio_mix,
)
from simone.video.video_working_folder import VideoWorkingFolder
from tests.video.test_music import LIBRARY, write_library

NEEDS_FFMPEG = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs FFmpeg")
NOOP = NoopRunSpan()

LOUDNORM_STDERR = """[Parsed_loudnorm_0 @ 0x1]
{
	"input_i" : "-23.51",
	"input_tp" : "-6.02",
	"input_lra" : "1.20",
	"input_thresh" : "-33.80",
	"output_i" : "-14.02",
	"output_tp" : "-1.00",
	"output_lra" : "1.10",
	"output_thresh" : "-24.20",
	"normalization_type" : "dynamic",
	"target_offset" : "0.02"
}
"""


class TestTheCommands:
    def test_the_voice_is_high_passed_and_gently_compressed_then_padded_to_the_video(
        self,
    ) -> None:
        graph = mix_filter_graph(video_seconds=12.5, music_gain=None)
        assert "highpass=f=80" in graph
        assert "acompressor=threshold=0.125:ratio=3" in graph
        assert "apad=whole_dur=12.5" in graph and "atrim=0:12.5" in graph
        assert "sidechaincompress" not in graph
        assert graph.endswith("[mixed]")

    def test_the_music_is_trimmed_faded_and_ducked_under_the_voice(self) -> None:
        graph = mix_filter_graph(video_seconds=30.0, music_gain=-21.5)
        assert "asplit=2[voice][voice_key]" in graph
        assert "[1:a]" in graph and "atrim=0:30.0" in graph and "volume=-21.5dB" in graph
        assert "afade=t=in:st=0:d=2.0" in graph and "afade=t=out:st=27.0:d=3.0" in graph
        assert "[music][voice_key]sidechaincompress=" in graph
        assert "amix=inputs=2:duration=first:normalize=0[mixed]" in graph

    def test_the_music_bed_sits_about_20_db_under_the_voice(self) -> None:
        assert MUSIC_BED_DB_UNDER_VOICE == 20.0
        assert music_gain_db(voice_lufs=-18.0, music_lufs=-12.0) == -26.0

    def test_the_second_loudness_pass_uses_what_the_first_measured(self) -> None:
        report = read_loudnorm_report(LOUDNORM_STDERR)
        assert report is not None
        assert loudnorm_apply_filter(report) == (
            "loudnorm=I=-14.0:TP=-1.5:LRA=11.0:measured_I=-23.51:measured_TP=-6.02:"
            "measured_LRA=1.20:measured_thresh=-33.80:offset=0.02:linear=true:print_format=json"
        )

    def test_a_report_ffmpeg_didnt_print_is_none(self) -> None:
        assert read_loudnorm_report("no json here") is None
        silent = LOUDNORM_STDERR.replace('"-23.51"', '"-inf"')
        assert read_loudnorm_report(silent) is None  # silence can't be normalised


def tone(path: Path, seconds: float, frequency: int, *, pulsed: bool = False) -> Path:
    """A test tone; ``pulsed`` switches it on and off twice a second, like speech."""
    source = f"sine=frequency={frequency}:sample_rate=48000:duration={seconds}"
    shaping = ["-af", "volume='if(lt(mod(t,0.5),0.3),1,0)':eval=frame"] if pulsed else []
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", source, *shaping, str(path)],
        check=True,
    )
    return path


def measured_loudness(path: Path) -> tuple[float, float]:
    finished = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", str(path), "-af", "loudnorm=print_format=json",
         "-f", "null", "-"],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    report = read_loudnorm_report(finished.stderr)
    assert report is not None
    return float(report.input_i), float(report.input_tp)


@NEEDS_FFMPEG
class TestTheRealMix:
    def test_voice_and_music_come_out_at_platform_loudness_and_the_videos_length(
        self, tmp_path: Path
    ) -> None:
        voice = tone(tmp_path / "voice.mp3", 6.0, 300, pulsed=True)
        music = tone(tmp_path / "music.mp3", 4.0, 440)  # shorter than the video: looped
        output = tmp_path / "mixed-audio.wav"

        loudness = FFmpegAudioMixer().mix(voice, music, output, video_seconds=8.0)

        assert loudness.integrated_lufs == pytest.approx(LOUDNESS_TARGET_LUFS, abs=1.0)
        # aimed at -1.5, so the video's AAC encoding (which adds a little) stays under -1 dBTP
        assert loudness.true_peak_dbtp <= -1.4
        lufs, _ = measured_loudness(output)
        assert lufs == pytest.approx(LOUDNESS_TARGET_LUFS, abs=1.0)
        probed = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=sample_rate",
             "-of", "json", str(output)],
            capture_output=True, text=True, check=True,
        )  # fmt: skip
        details = json.loads(probed.stdout)
        assert float(details["format"]["duration"]) == pytest.approx(8.0, abs=0.1)
        assert details["streams"][0]["sample_rate"] == "48000"

    def test_the_voice_alone_is_also_brought_to_platform_loudness(self, tmp_path: Path) -> None:
        voice = tone(tmp_path / "voice.mp3", 5.0, 300, pulsed=True)
        loudness = FFmpegAudioMixer().mix(voice, None, tmp_path / "out.wav", video_seconds=5.5)
        assert loudness.integrated_lufs == pytest.approx(LOUDNESS_TARGET_LUFS, abs=1.0)

    def test_a_track_that_wont_load_is_an_audio_mix_error(self, tmp_path: Path) -> None:
        voice = tone(tmp_path / "voice.mp3", 3.0, 300, pulsed=True)
        broken = tmp_path / "broken.mp3"
        broken.write_bytes(b"not audio")
        with pytest.raises(AudioMixError):
            FFmpegAudioMixer().mix(voice, broken, tmp_path / "out.wav", video_seconds=3.5)


@dataclass
class FakeMixer:
    """Fails when given music if ``music_fails``; fails always if ``always_fails``."""

    music_fails: bool = False
    always_fails: bool = False
    calls: list[Path | None] = field(default_factory=list)

    def mix(
        self, voice_path: Path, music_path: Path | None, output_path: Path, video_seconds: float
    ) -> MixLoudness:
        self.calls.append(music_path)
        if self.always_fails or (music_path is not None and self.music_fails):
            raise AudioMixError("ffmpeg failed")
        output_path.write_bytes(b"wav")
        return MixLoudness(integrated_lufs=-14.04, true_peak_dbtp=-1.02)


LION_TOPIC = "Why are some lions maneless?"


def working_folder(tmp_path: Path) -> VideoWorkingFolder:
    folder = VideoWorkingFolder(tmp_path / "work")
    folder.root.mkdir()
    folder.voice_path.write_bytes(b"mp3")
    return folder


class TestMusicNeverFailsTheVideo:
    def test_the_chosen_track_is_mixed_in_and_credited(self, tmp_path: Path) -> None:
        write_library(tmp_path / "music", LIBRARY)
        folder = working_folder(tmp_path)
        record = mix_the_audio(
            LION_TOPIC, folder, 10.0, mixer=FakeMixer(), music_dir=tmp_path / "music", trace=NOOP
        )
        assert record.music is not None and record.music.id == "windswept"
        assert record.mixed and folder.mixed_audio_path.is_file()
        assert audio_mix_notes(record) == [
            'Music: "Windswept" (Kevin MacLeod, incompetech.com)',
            "Loudness: -14.0 LUFS, true peak -1.0 dBTP",
        ]
        assert saved_audio_mix(folder, 10.0) == record

    def test_a_missing_library_makes_the_video_without_music(self, tmp_path: Path) -> None:
        folder = working_folder(tmp_path)
        mixer = FakeMixer()
        record = mix_the_audio(
            LION_TOPIC, folder, 10.0, mixer=mixer, music_dir=tmp_path / "nowhere", trace=NOOP
        )
        assert record.music is None and record.mixed
        assert mixer.calls == [None]
        # no folder path: notes go to the trace, and the tools check names the folder locally
        assert audio_mix_notes(record)[0] == "No music: the music library wasn't found"
        assert str(tmp_path) not in record.model_dump_json()

    def test_a_track_that_wont_mix_is_left_out_and_noted(self, tmp_path: Path) -> None:
        write_library(tmp_path / "music", LIBRARY)
        folder = working_folder(tmp_path)
        mixer = FakeMixer(music_fails=True)
        record = mix_the_audio(
            LION_TOPIC, folder, 10.0, mixer=mixer, music_dir=tmp_path / "music", trace=NOOP
        )
        assert record.music is None and record.mixed
        assert len(mixer.calls) == 2 and mixer.calls[1] is None
        assert audio_mix_notes(record)[0] == 'No music: "Windswept" couldn\'t be mixed in'

    def test_when_nothing_can_be_mixed_the_plain_voice_is_used(self, tmp_path: Path) -> None:
        folder = working_folder(tmp_path)
        record = mix_the_audio(
            LION_TOPIC,
            folder,
            10.0,
            mixer=FakeMixer(always_fails=True),
            music_dir=tmp_path / "nowhere",
            trace=NOOP,
        )
        assert not record.mixed
        assert not folder.mixed_audio_path.exists()
        assert "Loudness not adjusted: the audio couldn't be mixed" in audio_mix_notes(record)

    def test_a_saved_mix_for_another_length_is_not_reused(self, tmp_path: Path) -> None:
        folder = working_folder(tmp_path)
        mix_the_audio(
            LION_TOPIC, folder, 10.0, mixer=FakeMixer(), music_dir=tmp_path / "x", trace=NOOP
        )
        assert saved_audio_mix(folder, 10.0) is not None
        assert saved_audio_mix(folder, 12.0) is None
        folder.mixed_audio_path.unlink()
        assert saved_audio_mix(folder, 10.0) is None


def loudness_between(path: Path, start: float, end: float) -> float:
    finished = subprocess.run(
        ["ffmpeg", "-hide_banner", "-ss", str(start), "-to", str(end), "-i", str(path),
         "-af", "ebur128", "-f", "null", "-"],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return float(re.findall(r"I:\s+(-?[\d.]+) LUFS", finished.stderr)[-1])


@NEEDS_FFMPEG
def test_while_she_speaks_the_music_sits_18_to_25_db_under_the_voice(tmp_path: Path) -> None:
    voice = tone(tmp_path / "voice.wav", 8.0, 300)  # steady "speech" for the whole clip
    music = tmp_path / "music.wav"
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
         "anoisesrc=color=pink:duration=8:amplitude=0.3:seed=1", str(music)],
        check=True,
    )  # fmt: skip
    gain = music_gain_db(measured_loudness(voice)[0], measured_loudness(music)[0])
    graph = mix_filter_graph(video_seconds=8.0, music_gain=gain)
    # The graph's last part mixes the two; leave it off to hear each on its own.
    voice_and_ducked_music = graph.rsplit(";", 1)[0]
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-y", "-i", str(voice), "-i", str(music),
         "-filter_complex", voice_and_ducked_music,
         "-map", "[voice]", str(tmp_path / "v.wav"), "-map", "[ducked]", str(tmp_path / "d.wav")],
        check=True,
    )  # fmt: skip
    gap = loudness_between(tmp_path / "v.wav", 2.5, 4.5) - loudness_between(
        tmp_path / "d.wav", 2.5, 4.5
    )  # after the music's fade-in
    assert 18.0 <= gap <= 25.0


class TestTheVoiceMixedAlone:
    """The editorial-stack look has no music: the voice is cleaned up and set to platform
    loudness on its own, with no music note."""

    def test_the_voice_is_mixed_with_no_music_and_saved(self, tmp_path: Path) -> None:
        folder = working_folder(tmp_path)
        mixer = FakeMixer()
        record = mix_the_voice_alone(folder, 12.5, mixer=mixer, trace=NOOP)
        assert mixer.calls == [None]
        assert record.mixed and record.music is None and record.no_music_reason is None
        assert folder.mixed_audio_path.is_file()
        assert audio_mix_notes(record) == ["Loudness: -14.0 LUFS, true peak -1.0 dBTP"]
        assert saved_audio_mix(folder, 12.5) == record

    def test_a_mix_that_fails_leaves_the_plain_voice_with_a_note(self, tmp_path: Path) -> None:
        folder = working_folder(tmp_path)
        record = mix_the_voice_alone(folder, 12.5, mixer=FakeMixer(always_fails=True), trace=NOOP)
        assert not record.mixed and record.music is None
        assert audio_mix_notes(record) == [LOUDNESS_NOT_ADJUSTED_NOTE]
