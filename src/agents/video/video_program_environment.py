"""The environment variables given to the programs that make videos.

HyperFrames and the npm packages it brings along are other people's code, and they draw pages
written partly by an AI model. In Docker, Simone's keys are in its own environment, so passing
that on whole would hand them every key. They get only the variables they need to run.
"""

from collections.abc import Mapping

NAMES_VIDEO_PROGRAMS_NEED = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "SHELL",
        "TMPDIR",
        "LANG",
        "TZ",
        # Networks that need a proxy or their own certificates.
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
        "SSL_CERT_FILE",
        "NODE_EXTRA_CA_CERTS",
    }
)
NAME_STARTS_VIDEO_PROGRAMS_NEED = ("HYPERFRAMES_", "LC_", "XDG_")


def environment_for_video_programs(environ: Mapping[str, str]) -> dict[str, str]:
    """``environ`` cut down to what the video programs need, with HyperFrames' telemetry off."""
    needed = {
        name: value
        for name, value in environ.items()
        if name.upper() in NAMES_VIDEO_PROGRAMS_NEED
        or name.startswith(NAME_STARTS_VIDEO_PROGRAMS_NEED)
    }
    return {**needed, "HYPERFRAMES_NO_TELEMETRY": "1"}
