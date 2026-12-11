"""The video's sound: the voice cleaned up, quiet music ducked under it, at platform loudness.

The mix, one FFmpeg filter graph (FFmpeg's filters documentation):
- **voice:** high-pass at 80 Hz (rumble out), gentle 3:1 compression, padded with silence to
  the video's length (the last frame holds after the voice ends);
- **music:** looped (``-stream_loop -1``) and trimmed to the video's length, set about 20 dB
  under the voice (both are measured first, so every track sits alike), faded in over 2 s and
  out over the last 3 s, and ducked a little more while she speaks (``sidechaincompress``,
  keyed by the voice), so it sits about 18-25 dB under her voice as she speaks;
- **loudness:** two-pass ``loudnorm`` on the final mix to -14 LUFS integrated and under
  -1 dBTP true peak (aimed at -1.5, leaving room for the video's AAC encoding): the first pass
  measures, the second applies those measurements (linear, so the mix's dynamics are kept), at
  48 kHz.

The editorial-stack look has no music: ``mix_the_voice_alone`` runs the same voice clean-up and
loudness with no music at all.

**Music never fails the video.** With no library the voice is mixed alone; a track that won't
mix is dropped and the voice mixed alone; if even that fails the plain voice is used. Each case
leaves a note. The result is saved (``mixed-audio.wav`` and ``audio-mix.json``), so a rerun
of a failed render doesn't mix again.
"""

import json
import logging
import math
import re
import subprocess
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ValidationError

from simone.tracing import RunSpan
from simone.video.music import MusicTrack, choose_and_save_music
from simone.video.video_working_folder import (
    VideoWorkingFolder,
    move_into_place,
    partial_path_for,
    save_text_in_one_piece,
)

logger = logging.getLogger(__name__)

LOUDNESS_TARGET_LUFS = -14.0
TRUE_PEAK_LIMIT_DBTP = -1.0  # the platforms' ceiling
# What loudnorm aims for: the video's AAC encoding lifts the true peak a little (by 0.04 dB in
# the first test render), so aiming at the ceiling itself would end just over it.
TRUE_PEAK_TARGET_DBTP = -1.5
LOUDNESS_RANGE_LU = 11.0
MUSIC_BED_DB_UNDER_VOICE = 20.0
# How hard the music ducks while she speaks. Measured on a real voice clip and four library
# tracks: this gentle duck keeps the music about 19-23 dB under the voice during speech (a 0.02
# threshold at 4:1 sank it about 30 dB under, too quiet to hear).
DUCK_THRESHOLD = 0.1
DUCK_RATIO = 2
DEFAULT_MUSIC_GAIN_DB = -22.0  # when a loudness can't be measured
MUSIC_FADE_IN_SECONDS = 2.0
MUSIC_FADE_OUT_SECONDS = 3.0
MUSIC_MEASURE_SECONDS = 90  # enough of a track to know how loud it is
SAMPLE_RATE = 48000
FFMPEG_TIME_LIMIT_SECONDS = 300
NO_LIBRARY_REASON = "the music library wasn't found"
LOUDNESS_NOT_ADJUSTED_NOTE = "Loudness not adjusted: the audio couldn't be mixed"


class AudioMixError(Exception):
    """FFmpeg couldn't mix or measure the audio."""


class MixLoudness(BaseModel):
    """The finished mix's loudness, as loudnorm's second pass measured its output."""

    integrated_lufs: float
    true_peak_dbtp: float


class AudioMixer(Protocol):
    """Mixes the voice and (optionally) a music track (``FFmpegAudioMixer``); tests pass a
    fake."""

    def mix(
        self, voice_path: Path, music_path: Path | None, output_path: Path, video_seconds: float
    ) -> MixLoudness: ...


class LoudnormReport(BaseModel):
    """What ``loudnorm=print_format=json`` printed, kept as text so the second pass gets the
    exact figures."""

    model_config = {"extra": "ignore"}

    input_i: str
    input_tp: str
    input_lra: str
    input_thresh: str
    target_offset: str
    output_i: str | None = None
    output_tp: str | None = None


class AudioMixRecord(BaseModel):
    """How the audio was mixed, saved as ``audio-mix.json``."""

    video_seconds: float
    mixed: bool  # False: the plain voice is used
    music: MusicTrack | None
    no_music_reason: str | None = None
    loudness: MixLoudness | None = None


# --- the FFmpeg commands --------------------------------------------------------------------------


def music_gain_db(voice_lufs: float, music_lufs: float) -> float:
    """How much to turn the music up or down so it sits 20 dB under the voice."""
    return round(voice_lufs - MUSIC_BED_DB_UNDER_VOICE - music_lufs, 2)


def mix_filter_graph(video_seconds: float, music_gain: float | None) -> str:
    """The filter graph ending in ``[mixed]``: the voice alone when ``music_gain`` is
    ``None``, else the voice with the music ducked under it."""
    length = round(video_seconds, 3)
    voice = (
        f"[0:a]aresample={SAMPLE_RATE},aformat=channel_layouts=stereo,highpass=f=80,"
        "acompressor=threshold=0.125:ratio=3:attack=10:release=250:makeup=1,"
        f"apad=whole_dur={length},atrim=0:{length}"
    )
    if music_gain is None:
        return f"{voice}[mixed]"
    fade_out_start = round(max(length - MUSIC_FADE_OUT_SECONDS, 0.0), 3)
    music = (
        f"[1:a]aresample={SAMPLE_RATE},aformat=channel_layouts=stereo,atrim=0:{length},"
        f"asetpts=N/SR/TB,volume={music_gain}dB,"
        f"afade=t=in:st=0:d={MUSIC_FADE_IN_SECONDS},"
        f"afade=t=out:st={fade_out_start}:d={MUSIC_FADE_OUT_SECONDS}[music]"
    )
    return (
        f"{voice},asplit=2[voice][voice_key];"
        f"{music};"
        f"[music][voice_key]sidechaincompress=threshold={DUCK_THRESHOLD}:ratio={DUCK_RATIO}:"
        "attack=20:release=400[ducked];"
        "[voice][ducked]amix=inputs=2:duration=first:normalize=0[mixed]"
    )


def loudnorm_measure_filter() -> str:
    return (
        f"loudnorm=I={LOUDNESS_TARGET_LUFS}:TP={TRUE_PEAK_TARGET_DBTP}:LRA={LOUDNESS_RANGE_LU}:"
        "print_format=json"
    )


def loudnorm_apply_filter(measured: LoudnormReport) -> str:
    return (
        f"loudnorm=I={LOUDNESS_TARGET_LUFS}:TP={TRUE_PEAK_TARGET_DBTP}:LRA={LOUDNESS_RANGE_LU}:"
        f"measured_I={measured.input_i}:measured_TP={measured.input_tp}:"
        f"measured_LRA={measured.input_lra}:measured_thresh={measured.input_thresh}:"
        f"offset={measured.target_offset}:linear=true:print_format=json"
    )


def read_loudnorm_report(stderr: str) -> LoudnormReport | None:
    """The last JSON block loudnorm printed; ``None`` when there is none, or when the audio
    measured as silent (``-inf``), which can't be normalised."""
    blocks = re.findall(r"\{[^{}]*\}", stderr)
    if not blocks:
        return None
    try:
        report = LoudnormReport.model_validate(json.loads(blocks[-1]))
    except (ValueError, ValidationError):
        return None
    if not math.isfinite(_number(report.input_i)) or not math.isfinite(_number(report.input_tp)):
        return None
    return report


def _number(text: str) -> float:
    try:
        return float(text)
    except ValueError:
        return math.nan


class FFmpegAudioMixer:
    """Runs the mix with FFmpeg: measure, mix and measure, then mix and apply (two passes)."""

    def mix(
        self, voice_path: Path, music_path: Path | None, output_path: Path, video_seconds: float
    ) -> MixLoudness:
        inputs = ["-i", str(voice_path)]
        music_gain: float | None = None
        if music_path is not None:
            voice_loudness = self._measure([*inputs], "[0:a]" + loudnorm_measure_filter())
            music_loudness = self._measure(
                ["-t", str(MUSIC_MEASURE_SECONDS), "-i", str(music_path)],
                "[0:a]" + loudnorm_measure_filter(),
            )
            music_gain = music_gain_db(
                _number(voice_loudness.input_i), _number(music_loudness.input_i)
            )
            if not math.isfinite(music_gain):
                music_gain = DEFAULT_MUSIC_GAIN_DB
            inputs += ["-stream_loop", "-1", "-i", str(music_path)]
        graph = mix_filter_graph(video_seconds, music_gain)
        first_pass = self._measure(inputs, f"{graph};[mixed]{loudnorm_measure_filter()}")
        second_pass_graph = f"{graph};[mixed]{loudnorm_apply_filter(first_pass)}[out]"
        output = self._run(
            [
                *inputs,
                "-filter_complex",
                second_pass_graph,
                "-map",
                "[out]",
                "-ar",
                str(SAMPLE_RATE),
                "-c:a",
                "pcm_s16le",
                "-y",
                str(output_path),
            ]
        )
        applied = read_loudnorm_report(output)
        if applied is None or applied.output_i is None or applied.output_tp is None:
            raise AudioMixError("loudnorm printed no measurements")
        return MixLoudness(
            integrated_lufs=_number(applied.output_i), true_peak_dbtp=_number(applied.output_tp)
        )

    def _measure(self, inputs: list[str], graph: str) -> LoudnormReport:
        printed = self._run([*inputs, "-filter_complex", graph, "-f", "null", "-"])
        report = read_loudnorm_report(printed)
        if report is None:
            raise AudioMixError("the audio couldn't be measured (is it silent or unreadable?)")
        return report

    def _run(self, arguments: list[str]) -> str:
        """Run FFmpeg; returns what it printed to stderr (where loudnorm reports)."""
        command = ["ffmpeg", "-hide_banner", "-nostdin", *arguments]
        try:
            finished = subprocess.run(
                command,
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                timeout=FFMPEG_TIME_LIMIT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise AudioMixError(f"FFmpeg couldn't run: {type(error).__name__}") from None
        if finished.returncode != 0:
            last_line = (finished.stderr.strip().splitlines() or ["no message"])[-1]
            raise AudioMixError(f"FFmpeg exited {finished.returncode}: {last_line[:200]}")
        return finished.stderr


# --- the mixing, as part of the rendering step ----------------------------------------------------


def mix_the_audio(
    topic: str,
    folder: VideoWorkingFolder,
    video_seconds: float,
    *,
    mixer: AudioMixer,
    music_dir: Path,
    trace: RunSpan,
) -> AudioMixRecord:
    """Choose the music, mix it under the voice and save the result. Never raises for a music
    or mixing problem (see the module docstring)."""
    with trace.stage(
        "mix_audio", "span", input={"video_seconds": video_seconds}
    ) as span:  # no folder paths in the trace: they hold the owner's home folder
        track = choose_and_save_music(topic, folder, music_dir)
        no_music_reason = None if track is not None else NO_LIBRARY_REASON
        loudness: MixLoudness | None = None
        if track is not None:
            loudness = _try_mix(mixer, folder, music_dir / track.file, video_seconds)
            if loudness is None:
                no_music_reason = f'"{track.title}" couldn\'t be mixed in'
                track = None
        if loudness is None:
            loudness = _try_mix(mixer, folder, None, video_seconds)
        record = AudioMixRecord(
            video_seconds=video_seconds,
            mixed=loudness is not None,
            music=track,
            no_music_reason=no_music_reason,
            loudness=loudness,
        )
        span.set_output(
            {
                "track": track.title if track else None,
                "no_music_reason": no_music_reason,
                "integrated_lufs": loudness.integrated_lufs if loudness else None,
                "true_peak_dbtp": loudness.true_peak_dbtp if loudness else None,
            }
        )
    save_text_in_one_piece(folder.audio_mix_path, record.model_dump_json(indent=2))
    return record


def mix_the_voice_alone(
    folder: VideoWorkingFolder,
    video_seconds: float,
    *,
    mixer: AudioMixer,
    trace: RunSpan,
) -> AudioMixRecord:
    """The voice cleaned up and set to platform loudness with no music (the editorial-stack look
    has none), saved like ``mix_the_audio``'s result. Never raises: when the mix fails, the
    plain voice is used and the notes say the loudness wasn't adjusted."""
    with trace.stage("mix_audio", "span", input={"video_seconds": video_seconds}) as span:
        loudness = _try_mix(mixer, folder, None, video_seconds)
        record = AudioMixRecord(
            video_seconds=video_seconds,
            mixed=loudness is not None,
            music=None,
            loudness=loudness,
        )
        span.set_output(
            {
                "track": None,
                "integrated_lufs": loudness.integrated_lufs if loudness else None,
                "true_peak_dbtp": loudness.true_peak_dbtp if loudness else None,
            }
        )
    save_text_in_one_piece(folder.audio_mix_path, record.model_dump_json(indent=2))
    return record


def _try_mix(
    mixer: AudioMixer, folder: VideoWorkingFolder, music_path: Path | None, video_seconds: float
) -> MixLoudness | None:
    """One mix, written under a temporary name and moved into place only when it worked."""
    unchecked = partial_path_for(folder.mixed_audio_path)
    try:
        loudness = mixer.mix(folder.voice_path, music_path, unchecked, video_seconds)
    except Exception as error:  # music and mixing never fail the video
        logger.warning("mixing the audio failed (music: %s): %s", music_path, error)
        unchecked.unlink(missing_ok=True)
        return None
    move_into_place(unchecked, folder.mixed_audio_path)
    return loudness


def saved_audio_mix(folder: VideoWorkingFolder, video_seconds: float) -> AudioMixRecord | None:
    """The saved mix, when it is for a video of this length and its audio is still there."""
    try:
        record = AudioMixRecord.model_validate_json(folder.audio_mix_path.read_bytes())
    except (OSError, ValidationError):
        return None
    if abs(record.video_seconds - video_seconds) > 0.001:
        return None
    if record.mixed and not folder.mixed_audio_path.is_file():
        return None
    return record


def audio_mix_notes(record: AudioMixRecord) -> list[str]:
    """The run summary's lines: the music used (or why there is none) and the loudness."""
    notes: list[str] = []
    if record.music is not None:
        notes.append(f'Music: "{record.music.title}" (Kevin MacLeod, incompetech.com)')
    elif record.no_music_reason:
        notes.append(f"No music: {record.no_music_reason}")
    if record.loudness is not None:
        notes.append(
            f"Loudness: {record.loudness.integrated_lufs:.1f} LUFS, "
            f"true peak {record.loudness.true_peak_dbtp:.1f} dBTP"
        )
    else:
        notes.append(LOUDNESS_NOT_ADJUSTED_NOTE)
    return notes
