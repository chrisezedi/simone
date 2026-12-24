"""A video's working folder: where each step saves its output before the next begins (ADR 0035).

Layout, one folder per brief under ``video_work_dir``:

    pictures/frame-01.jpg    the frame's picture (JPEG, PNG or WebP)
    pictures/frame-01.json   what was chosen for it, and its credit (``FramePicture``)
    voice.mp3                the whole script, voiced
    transcript.json          the words speech-to-text heard in the voice (``VoiceTranscript``)
    word-timings.json        every script word's time, when the timing is exact (``WordAlignment``)
    timing.json              each frame's start and length (``FrameTimings``)
    music-choice.json        the music track chosen for the video (``MusicChoice``)
    mixed-audio.wav          the voice and music mixed at platform loudness
    audio-mix.json           how the audio was mixed: the track, its credit, the loudness
    render/                  the HyperFrames page, its assets, and render/video.mp4
    job-record.json          money spent per step, and the render time (``VideoJobRecord``)

Every file is saved in one piece: written under a hidden ``.partial`` name, then renamed, so a
half-written file never looks saved. Retry trusts only files that are complete and checked.
"""

import os
import shutil
from pathlib import Path


def partial_path_for(path: Path) -> Path:
    """Where a file is written before it is complete: hidden, keeping its extension (HyperFrames
    picks the output format from it)."""
    return path.with_name(f".{path.stem}.partial{path.suffix}")


def save_bytes_in_one_piece(path: Path, data: bytes) -> None:
    """Write ``data`` to ``path`` under a temporary name, then rename it into place."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = partial_path_for(path)
    try:
        partial.write_bytes(data)
        os.replace(partial, path)
    finally:
        partial.unlink(missing_ok=True)


def save_text_in_one_piece(path: Path, text: str) -> None:
    save_bytes_in_one_piece(path, text.encode("utf-8"))


def copy_file_in_one_piece(source: Path, destination: Path) -> None:
    """Copy ``source`` to ``destination`` under a temporary name, then rename it into place."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = partial_path_for(destination)
    try:
        shutil.copyfile(source, partial)
        os.replace(partial, destination)
    finally:
        partial.unlink(missing_ok=True)


def move_into_place(partial: Path, path: Path) -> None:
    """Rename a checked, complete file to its saved name."""
    os.replace(partial, path)


class VideoWorkingFolder:
    """The paths of one video's working folder."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.pictures_dir = root / "pictures"
        self.voice_path = root / "voice.mp3"
        self.transcript_path = root / "transcript.json"
        self.word_timings_path = root / "word-timings.json"
        self.timing_path = root / "timing.json"
        self.music_choice_path = root / "music-choice.json"
        self.mixed_audio_path = root / "mixed-audio.wav"
        self.audio_mix_path = root / "audio-mix.json"
        self.render_dir = root / "render"
        self.rendered_video_path = self.render_dir / "video.mp4"

    def remove_what_was_made_from_the_voice(self) -> None:
        """Before a new voice is made: its transcript, the word and frame timings, the mix and
        the rendered video all came from the old voice, so none may be reused (new audio with
        old caption times could show words early). The music choice stays: it depends only on
        the topic."""
        for path in (
            self.transcript_path,
            self.word_timings_path,
            self.timing_path,
            self.mixed_audio_path,
            self.audio_mix_path,
            self.rendered_video_path,
        ):
            path.unlink(missing_ok=True)

    def remove_what_a_saved_video_no_longer_needs(self) -> None:
        """Once the video is safely in the video library: the render (the HyperFrames page, its
        copies of the pictures, and the video) and the mixed audio go. The voice, timings,
        plan and pictures stay, for a re-make and for looking at."""
        shutil.rmtree(self.render_dir, ignore_errors=True)
        self.mixed_audio_path.unlink(missing_ok=True)

    def empty(self) -> None:
        """Start fresh: remove everything, keep the folder."""
        self.delete()
        self.root.mkdir(parents=True, exist_ok=True)

    def delete(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)
