"""The server image downloads HyperFrames ahead of time: it must be the version Simone runs."""

import re
from pathlib import Path

from core.config import HYPERFRAMES_VERSION

DOCKERFILE = Path(__file__).resolve().parent.parent / "Dockerfile"


def test_the_image_holds_the_hyperframes_version_simone_runs() -> None:
    versions_in_the_image = re.findall(r"hyperframes@([\d.]+)", DOCKERFILE.read_text("utf-8"))
    assert versions_in_the_image == [HYPERFRAMES_VERSION]
