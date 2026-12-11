"""Finder's reveal: the recorded path as its own argument, and a failure named. ``subprocess.run``
is faked, so no Finder window opens."""

import subprocess
from pathlib import Path

import pytest

from simone.api.show_in_folder import RevealFailedError, reveal_in_finder


def test_it_runs_open_r_with_the_path_as_one_argument(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def run(args: list[str], **options: object) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    reveal_in_finder(Path("/Downloads/Simone Videos/a; rm -rf ~.mp4"))
    assert calls == [["open", "-R", "/Downloads/Simone Videos/a; rm -rf ~.mp4"]]


def test_a_failed_reveal_is_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    def run(args: list[str], **options: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 1, "", "The file does not exist.")

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(RevealFailedError, match="does not exist"):
        reveal_in_finder(Path("/nowhere.mp4"))
