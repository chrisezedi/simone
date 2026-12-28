"""The programs that make videos run downloaded packages: they must never be given Simone's keys."""

from agents.video.video_program_environment import environment_for_video_programs


def test_keys_and_settings_are_left_out() -> None:
    environment = environment_for_video_programs(
        {
            "PATH": "/usr/bin",
            "HOME": "/home/simone",
            "HYPERFRAMES_BROWSER_PATH": "/usr/bin/chromium",
            "https_proxy": "http://proxy.example:3128",
            "OPENROUTER_API_KEY": "secret",
            "DATABASE_URL": "postgresql://u:p@localhost/simone",
            "SOME_FUTURE_TOKEN": "secret",
        }
    )

    assert environment == {
        "PATH": "/usr/bin",
        "HOME": "/home/simone",
        "HYPERFRAMES_BROWSER_PATH": "/usr/bin/chromium",
        "https_proxy": "http://proxy.example:3128",
        "HYPERFRAMES_NO_TELEMETRY": "1",
    }
