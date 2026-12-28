"""Tests for environment loading."""

from collections.abc import Mapping
from pathlib import Path

import pytest

from core.config import (
    HYPERFRAMES_VERSION,
    JUDGE_PINS,
    JUDGE_TRUE_PROMPT_VERSION,
    PINS,
    PUBLISHER_PINS,
    SCRIPTWRITER_PINS,
    VIDEO_VOICE,
    ConfigError,
    load_settings,
    load_settings_from_env,
    read_env_value,
    require_langfuse_keys,
)
from tests.local_prompt_mode import ENVIRON_WITHOUT_LANGFUSE, LANGFUSE_VARIABLE_NAMES

REQUIRED = {
    "OPENROUTER_API_KEY": "or-secret-123",
    "EXA_API_KEY": "exa-secret-456",
    "LANGFUSE_PUBLIC_KEY": "pk-lf-1",
    "LANGFUSE_SECRET_KEY": "sk-lf-2",
    "LANGFUSE_BASE_URL": "https://cloud.langfuse.com",
    "DATABASE_URL": "postgresql://u:p@localhost:5433/simone",
}


def test_loads_required_and_defaults() -> None:
    settings = load_settings(REQUIRED)
    assert settings.openrouter_api_key == "or-secret-123"
    assert settings.exa_api_key == "exa-secret-456"
    assert settings.langfuse_public_key == "pk-lf-1"
    assert settings.langfuse_secret_key == "sk-lf-2"
    assert settings.langfuse_base_url == "https://cloud.langfuse.com"
    assert settings.database_url == "postgresql://u:p@localhost:5433/simone"
    assert settings.test_database_url is None
    assert settings.max_concurrent_runs == 2
    assert settings.port == 8000


def test_tracing_environment_is_read_like_every_other_setting() -> None:
    """So no command needs ``--env-file``: Langfuse gets it from settings, not the shell."""
    settings = load_settings({**REQUIRED, "LANGFUSE_TRACING_ENVIRONMENT": " development "})
    assert settings.langfuse_tracing_environment == "development"
    assert load_settings(REQUIRED).langfuse_tracing_environment is None


def test_tracing_environment_comes_from_the_env_file(
    clean_environ: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env_file = tmp_path / ".env"
    lines = [f"{k}={v}" for k, v in REQUIRED.items()] + ["LANGFUSE_TRACING_ENVIRONMENT=development"]
    env_file.write_text("\n".join(lines))
    assert load_settings_from_env(env_file=env_file).langfuse_tracing_environment == "development"


def test_loads_optional_values() -> None:
    env = {
        **REQUIRED,
        "TEST_DATABASE_URL": "postgresql://u:p@localhost:5433/simone_test",
        "SIMONE_MAX_CONCURRENT_RUNS": "4",
        "SIMONE_PORT": "9001",
    }
    settings = load_settings(env)
    assert settings.test_database_url == "postgresql://u:p@localhost:5433/simone_test"
    assert settings.max_concurrent_runs == 4
    assert settings.port == 9001


@pytest.mark.parametrize("name", sorted(REQUIRED))
def test_missing_required_variable_is_named(name: str) -> None:
    env = {k: v for k, v in REQUIRED.items() if k != name}
    with pytest.raises(ConfigError, match=name):
        load_settings(env)


def test_empty_required_variable_counts_as_missing() -> None:
    with pytest.raises(ConfigError, match="EXA_API_KEY"):
        load_settings({**REQUIRED, "EXA_API_KEY": "  "})


@pytest.mark.parametrize("value", ["0", "-1", "two", "1.5"])
def test_invalid_max_concurrent_runs(value: str) -> None:
    with pytest.raises(ConfigError, match="SIMONE_MAX_CONCURRENT_RUNS"):
        load_settings({**REQUIRED, "SIMONE_MAX_CONCURRENT_RUNS": value})


@pytest.mark.parametrize("value", ["abc", "0", "70000"])
def test_invalid_port(value: str) -> None:
    with pytest.raises(ConfigError, match="SIMONE_PORT"):
        load_settings({**REQUIRED, "SIMONE_PORT": value})


def test_blank_optional_values_use_defaults() -> None:
    env = {
        **REQUIRED,
        "SIMONE_PORT": "",
        "SIMONE_MAX_CONCURRENT_RUNS": " ",
        "TEST_DATABASE_URL": "",
    }
    settings = load_settings(env)
    assert settings.port == 8000
    assert settings.max_concurrent_runs == 2
    assert settings.test_database_url is None


def test_errors_never_echo_values() -> None:
    env = {**REQUIRED, "SIMONE_MAX_CONCURRENT_RUNS": "not-a-number-xyz"}
    with pytest.raises(ConfigError) as info:
        load_settings(env)
    message = str(info.value)
    assert "not-a-number-xyz" not in message
    for value in REQUIRED.values():
        assert value not in message


def test_strips_surrounding_quotes() -> None:
    env = {
        **REQUIRED,
        "LANGFUSE_BASE_URL": '"https://cloud.langfuse.com"',
        "OPENROUTER_API_KEY": "'or-secret-123'",
    }
    settings = load_settings(env)
    assert settings.langfuse_base_url == "https://cloud.langfuse.com"
    assert settings.openrouter_api_key == "or-secret-123"


BOARD_ORIGINS = ("http://localhost:5173", "http://127.0.0.1:5173")


def test_cors_origins_default_to_the_boards_local_addresses() -> None:
    assert load_settings(REQUIRED).cors_origins == BOARD_ORIGINS
    assert load_settings({**REQUIRED, "SIMONE_CORS_ORIGINS": " "}).cors_origins == BOARD_ORIGINS


def test_cors_origins_are_a_comma_separated_list() -> None:
    env = {**REQUIRED, "SIMONE_CORS_ORIGINS": " https://board.example.com/ , http://127.0.0.1:5173"}
    assert load_settings(env).cors_origins == (
        "https://board.example.com",
        "http://127.0.0.1:5173",
    )


@pytest.mark.parametrize("value", ["*", "board.example.com", "http://ok.test, ftp://x", ","])
def test_invalid_cors_origins_are_named(value: str) -> None:
    with pytest.raises(ConfigError, match="SIMONE_CORS_ORIGINS"):
        load_settings({**REQUIRED, "SIMONE_CORS_ORIGINS": value})


def test_cors_origins_come_from_the_env_file(
    clean_environ: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env_file = tmp_path / ".env"
    lines = [f"{k}={v}" for k, v in REQUIRED.items()] + [
        "SIMONE_CORS_ORIGINS=https://board.example.com"
    ]
    env_file.write_text("\n".join(lines))
    settings = load_settings_from_env(env_file=env_file)
    assert settings.cors_origins == ("https://board.example.com",)


def test_pins() -> None:
    assert PINS.steps["plan"].model == "openai/gpt-6-luna"
    assert PINS.steps["extract"].model == "openai/gpt-6-luna"
    assert PINS.steps["synthesize"].model == "openai/gpt-6.2-sol"
    writer_steps = {
        name: pin for name, pin in PINS.steps.items() if name not in {"reflect", "judge_true"}
    }
    assert all(pin.provider == "openai" for pin in writer_steps.values())


def test_the_gate_judge_is_pinned_with_the_pipeline_and_its_prompt_version_is_locked() -> None:
    """ADR 0012: the gate's factual judge is the calibrated pair, locked in code."""
    assert PINS.steps["judge_true"] == JUDGE_PINS.steps["judge_true"]
    assert PINS.steps["judge_true"].model == "anthropic/claude-sonnet-5.5"
    assert PINS.steps["judge_true"].provider == "anthropic"
    assert JUDGE_TRUE_PROMPT_VERSION == 1


def test_reviewer_is_a_different_model_family_from_the_writer() -> None:
    """Owner decision (2026-11-24): the reviewer must not review its own family's work."""
    reflect = PINS.steps["reflect"]
    assert reflect.model == "google/gemini-4-argon"
    assert reflect.provider == "google-vertex/global"
    assert reflect.reasoning_effort == "medium"
    assert reflect.model.split("/")[0] != PINS.steps["synthesize"].model.split("/")[0]
    assert PINS.embedding_model == "openai/text-embedding-3-small"
    assert PINS.exa == {"type": "auto", "num_results": 5, "max_characters": 20000}


def test_the_main_answer_steps_use_the_models_of_the_steps_they_sit_beside() -> None:
    """Choosing the main answer thinks like the brief's writer; the second searches are written
    like the first (owner decision, 2026-12-16)."""
    assert PINS.steps["choose_main_answer"] == PINS.steps["synthesize"]
    assert PINS.steps["enriching_queries"] == PINS.steps["target_queries"]


def test_the_scriptwriter_writes_with_claude_opus_at_medium_effort() -> None:
    write_script_pin = SCRIPTWRITER_PINS.steps["write_script"]
    assert write_script_pin.model == "anthropic/claude-opus-5.5"
    assert write_script_pin.provider == "anthropic"
    assert write_script_pin.reasoning_effort == "medium"


def test_the_publisher_writes_posts_with_the_scriptwriters_model_and_effort() -> None:
    write_post_pin = PUBLISHER_PINS.steps["write_post"]
    assert write_post_pin == SCRIPTWRITER_PINS.steps["write_script"]


def test_the_publisher_pin_is_never_copied_onto_simones_briefs() -> None:
    assert "write_post" not in PINS.steps


def test_the_scriptwriter_pin_is_never_copied_onto_simones_briefs() -> None:
    """PINS is stored on every brief, so the scriptwriter's step must stay out of it."""
    assert "write_script" not in PINS.steps


# --- Reading from the real environment and a .env file (pydantic-settings) ---

ALL_VARIABLES = (
    *REQUIRED,
    "TEST_DATABASE_URL",
    "LANGFUSE_TRACING_ENVIRONMENT",
    "SIMONE_MAX_CONCURRENT_RUNS",
    "SIMONE_PORT",
    "SIMONE_USE_LOCAL_PROMPTS",
    "SIMONE_HOST",
)


@pytest.fixture
def clean_environ(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """Remove every Simone variable from the process environment for this test."""
    for name in ALL_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def write_env_file(path: Path, values: Mapping[str, str]) -> Path:
    path.write_text("".join(f'{name}="{value}"\n' for name, value in values.items()))
    return path


def test_load_from_env_reads_dotenv_file(clean_environ: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env_file = write_env_file(tmp_path / ".env", {**REQUIRED, "SIMONE_PORT": "9100"})
    settings = load_settings_from_env(env_file=env_file)
    assert settings.exa_api_key == "exa-secret-456"
    assert settings.langfuse_base_url == "https://cloud.langfuse.com"
    assert settings.port == 9100


def test_process_environment_overrides_dotenv_file(
    clean_environ: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env_file = write_env_file(tmp_path / ".env", REQUIRED)
    clean_environ.setenv("EXA_API_KEY", "from-process")
    assert load_settings_from_env(env_file=env_file).exa_api_key == "from-process"


def test_load_from_env_without_file_names_missing_variable(
    clean_environ: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with pytest.raises(ConfigError, match="OPENROUTER_API_KEY"):
        load_settings_from_env(env_file=tmp_path / "missing.env")


def test_database_url_helpers_read_dotenv_file(
    clean_environ: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env_file = write_env_file(
        tmp_path / ".env",
        {
            "DATABASE_URL": "postgresql://u:p@localhost:5433/simone",
            "TEST_DATABASE_URL": "postgresql://u:p@localhost:5433/simone_test",
        },
    )
    assert read_env_value("DATABASE_URL", env_file=env_file) == (
        "postgresql://u:p@localhost:5433/simone"
    )
    assert read_env_value("TEST_DATABASE_URL", env_file=env_file) == (
        "postgresql://u:p@localhost:5433/simone_test"
    )
    assert read_env_value("TEST_DATABASE_URL", env_file=tmp_path / "missing.env") is None


def test_video_folders_and_render_limit_have_defaults() -> None:
    settings = load_settings(REQUIRED)
    home = Path.home()
    # The video library sits in Simone's own folder: macOS can block reading ~/Downloads.
    assert settings.videos_dir == home / "Library" / "Application Support" / "Simone" / "videos"
    assert settings.video_work_dir == (
        home / "Library" / "Application Support" / "Simone" / "video-work"
    )
    assert settings.render_time_limit_seconds == 15 * 60
    assert settings.music_dir == home / "Library" / "Application Support" / "Simone" / "music"


def test_video_folders_and_render_limit_can_be_set(tmp_path: Path) -> None:
    settings = load_settings(
        {
            **REQUIRED,
            "SIMONE_VIDEOS_DIR": str(tmp_path / "videos"),
            "SIMONE_VIDEO_WORK_DIR": "~/work",
            "SIMONE_RENDER_TIME_LIMIT_SECONDS": "5",
            "SIMONE_MUSIC_DIR": str(tmp_path / "music"),
        }
    )
    assert settings.music_dir == tmp_path / "music"
    assert settings.videos_dir == tmp_path / "videos"
    assert settings.video_work_dir == Path.home() / "work"  # ~ is expanded
    assert settings.render_time_limit_seconds == 5


@pytest.mark.parametrize("value", ["0", "x", "-1"])
def test_invalid_render_time_limit(value: str) -> None:
    with pytest.raises(ConfigError, match="SIMONE_RENDER_TIME_LIMIT_SECONDS"):
        load_settings({**REQUIRED, "SIMONE_RENDER_TIME_LIMIT_SECONDS": value})


def test_the_video_agent_uses_the_owners_models_and_voice() -> None:
    assert VIDEO_VOICE.model == "qwen/qwen-audio-3.1-tts-plus"
    assert VIDEO_VOICE.voice == "xunanchuan_v3.1"
    assert VIDEO_VOICE.instructions.startswith("A warm, calm female narrator")
    assert VIDEO_VOICE.price_per_character_usd == 0.00003
    assert HYPERFRAMES_VERSION == "0.9.58"


def test_a_video_may_spend_4_dollars_unless_set_otherwise() -> None:
    assert load_settings(REQUIRED).video_cost_limit_usd == 4.0
    changed = load_settings({**REQUIRED, "SIMONE_VIDEO_COST_LIMIT_USD": "0.10"})
    assert changed.video_cost_limit_usd == 0.10


@pytest.mark.parametrize("value", ["0", "-1", "x", "nan", "inf", "1000"])
def test_invalid_video_cost_limit(value: str) -> None:
    with pytest.raises(ConfigError, match="SIMONE_VIDEO_COST_LIMIT_USD"):
        load_settings({**REQUIRED, "SIMONE_VIDEO_COST_LIMIT_USD": value})


def test_card_videos_use_opus_with_the_owners_key_and_its_list_price() -> None:
    from core.config import VIDEO_OPUS_PRICE, VIDEO_SCENE_PINS

    plan = VIDEO_SCENE_PINS.steps["video_plan_cards"]
    pick = VIDEO_SCENE_PINS.steps["video_pick_photo"]
    assert (plan.model, plan.provider, plan.reasoning_effort) == (
        "anthropic/claude-opus-5.5",
        "anthropic",
        "medium",
    )
    assert (pick.model, pick.provider, pick.reasoning_effort) == (
        "anthropic/claude-opus-5.5",
        "anthropic",
        "low",
    )
    assert (VIDEO_OPUS_PRICE.input_usd_per_million, VIDEO_OPUS_PRICE.output_usd_per_million) == (
        4,
        20,
    )


def test_youtube_settings_are_optional_and_missing_ones_never_stop_the_server() -> None:
    settings = load_settings(REQUIRED)
    assert settings.youtube_client_id is None
    assert settings.youtube_client_secret is None
    assert settings.pretend_youtube_url is None


def test_youtube_settings_are_read_and_trimmed() -> None:
    settings = load_settings(
        {
            **REQUIRED,
            "YOUTUBE_CLIENT_ID": " client-id-1 ",
            "YOUTUBE_CLIENT_SECRET": "client-secret-2",
            "SIMONE_PRETEND_YOUTUBE_URL": "http://127.0.0.1:8002/",
        }
    )
    assert settings.youtube_client_id == "client-id-1"
    assert settings.youtube_client_secret == "client-secret-2"
    assert settings.pretend_youtube_url == "http://127.0.0.1:8002"


def test_the_youtube_client_secret_never_shows_when_settings_are_printed() -> None:
    settings = load_settings({**REQUIRED, "YOUTUBE_CLIENT_SECRET": "client-secret-2"})
    assert "client-secret-2" not in repr(settings)


@pytest.mark.parametrize("address", ["http://127.0.0.1:8002", "http://localhost:9"])
def test_the_pretend_youtube_address_accepts_only_this_machine_with_a_port(address: str) -> None:
    settings = load_settings({**REQUIRED, "SIMONE_PRETEND_YOUTUBE_URL": address})
    assert settings.pretend_youtube_url == address


@pytest.mark.parametrize(
    "address",
    [
        "https://127.0.0.1:8002",
        "http://127.0.0.1",
        "http://127.0.0.1:abc",
        "http://127.0.0.1:8002/path",
        "http://127.0.0.1:8002/?x=1",
        "http://127.0.0.1:8002?x=1",
        "http://127.0.0.1:8002#frag",
        "http://user:pw@127.0.0.1:8002",
        "http://example.com:8002",
        "http://127.0.0.1.evil.com:8002",
        "http://localhost@evil.com:8002",
        "http://0.0.0.0:8002",
        "http://127.0.0.1:99999",
        "http://127.0.0.1:8002//",
        "not a url",
    ],
)
def test_a_bad_pretend_youtube_address_is_named(address: str) -> None:
    with pytest.raises(ConfigError, match="SIMONE_PRETEND_YOUTUBE_URL"):
        load_settings({**REQUIRED, "SIMONE_PRETEND_YOUTUBE_URL": address})


def test_a_bad_pretend_youtube_address_with_a_password_is_not_echoed() -> None:
    with pytest.raises(ConfigError) as error:
        load_settings({**REQUIRED, "SIMONE_PRETEND_YOUTUBE_URL": "http://user:pw@127.0.0.1:1"})
    assert "pw" not in str(error.value)


def test_youtube_settings_come_from_the_env_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in REQUIRED:
        monkeypatch.setenv(name, REQUIRED[name])
    for name in ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "SIMONE_PRETEND_YOUTUBE_URL"):
        monkeypatch.delenv(name, raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "YOUTUBE_CLIENT_ID=from-file\nSIMONE_PRETEND_YOUTUBE_URL=http://localhost:1\n"
    )
    settings = load_settings_from_env(env_file=env_file)
    assert settings.youtube_client_id == "from-file"
    assert settings.pretend_youtube_url == "http://localhost:1"


def test_instagram_settings_are_optional() -> None:
    settings = load_settings(REQUIRED)
    assert settings.instagram_access_token is None
    assert settings.pretend_instagram_url is None


def test_instagram_settings_come_from_the_env_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in REQUIRED:
        monkeypatch.setenv(name, REQUIRED[name])
    for name in ("INSTAGRAM_ACCESS_TOKEN", "SIMONE_PRETEND_INSTAGRAM_URL"):
        monkeypatch.delenv(name, raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "INSTAGRAM_ACCESS_TOKEN=' token-1 '\nSIMONE_PRETEND_INSTAGRAM_URL=http://127.0.0.1:8003/\n"
    )
    settings = load_settings_from_env(env_file=env_file)
    assert settings.instagram_access_token == "token-1"
    assert settings.pretend_instagram_url == "http://127.0.0.1:8003"


def test_the_instagram_token_never_shows_when_settings_are_printed() -> None:
    settings = load_settings({**REQUIRED, "INSTAGRAM_ACCESS_TOKEN": "instagram-token-1"})
    assert "instagram-token-1" not in repr(settings)


def test_a_pretend_instagram_address_on_another_machine_is_refused() -> None:
    with pytest.raises(ConfigError, match="SIMONE_PRETEND_INSTAGRAM_URL"):
        load_settings({**REQUIRED, "SIMONE_PRETEND_INSTAGRAM_URL": "http://example.com:8003"})


# Local prompts: with SIMONE_USE_LOCAL_PROMPTS=true Simone runs without a Langfuse account.


def test_prompts_come_from_langfuse_unless_local_prompts_are_asked_for() -> None:
    assert load_settings(REQUIRED).use_local_prompts is False
    assert load_settings({**REQUIRED, "SIMONE_USE_LOCAL_PROMPTS": " "}).use_local_prompts is False
    off = load_settings({**REQUIRED, "SIMONE_USE_LOCAL_PROMPTS": "false"})
    assert off.use_local_prompts is False


@pytest.mark.parametrize("value", ["yes", "1", "True", "on"])
def test_a_local_prompts_value_other_than_true_or_false_is_refused(value: str) -> None:
    with pytest.raises(ConfigError, match="SIMONE_USE_LOCAL_PROMPTS"):
        load_settings({**REQUIRED, "SIMONE_USE_LOCAL_PROMPTS": value})


def test_local_prompts_need_no_langfuse_keys() -> None:
    settings = load_settings(ENVIRON_WITHOUT_LANGFUSE)
    assert settings.use_local_prompts is True
    assert settings.find_langfuse_keys() is None


def test_blank_langfuse_keys_count_as_not_set_with_local_prompts() -> None:
    blank_keys = dict.fromkeys(LANGFUSE_VARIABLE_NAMES, "")
    settings = load_settings({**ENVIRON_WITHOUT_LANGFUSE, **blank_keys})
    assert settings.find_langfuse_keys() is None


def test_local_prompts_keep_all_three_langfuse_keys_when_they_are_set() -> None:
    settings = load_settings({**REQUIRED, "SIMONE_USE_LOCAL_PROMPTS": "true"})
    keys = require_langfuse_keys(settings)
    assert (keys.public_key, keys.secret_key, keys.base_url) == (
        "pk-lf-1",
        "sk-lf-2",
        "https://cloud.langfuse.com",
    )
    assert settings.find_langfuse_keys() == keys


@pytest.mark.parametrize("missing_name", LANGFUSE_VARIABLE_NAMES)
def test_some_but_not_all_langfuse_keys_names_the_missing_one(missing_name: str) -> None:
    environ = {**REQUIRED, "SIMONE_USE_LOCAL_PROMPTS": "true"}
    del environ[missing_name]
    with pytest.raises(ConfigError, match=missing_name):
        load_settings(environ)


def test_a_command_that_needs_langfuse_names_the_key_it_is_missing() -> None:
    settings = load_settings(ENVIRON_WITHOUT_LANGFUSE)
    with pytest.raises(ConfigError, match="LANGFUSE_PUBLIC_KEY"):
        require_langfuse_keys(settings)


def test_the_local_prompts_setting_comes_from_the_env_file(
    clean_environ: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("\n".join(f"{k}={v}" for k, v in ENVIRON_WITHOUT_LANGFUSE.items()))
    assert load_settings_from_env(env_file=env_file).use_local_prompts is True


# The address the server listens on (SIMONE_HOST).


def test_the_server_listens_on_this_computer_only_unless_told_otherwise() -> None:
    assert load_settings(REQUIRED).host == "127.0.0.1"
    assert load_settings({**REQUIRED, "SIMONE_HOST": " "}).host == "127.0.0.1"


@pytest.mark.parametrize("host", ["127.0.0.1", "0.0.0.0"])
def test_the_two_allowed_listening_addresses(host: str) -> None:
    assert load_settings({**REQUIRED, "SIMONE_HOST": host}).host == host


@pytest.mark.parametrize("host", ["localhost", "192.168.1.20", "::", "0.0.0.0:8000"])
def test_any_other_listening_address_is_refused(host: str) -> None:
    with pytest.raises(ConfigError, match="SIMONE_HOST"):
        load_settings({**REQUIRED, "SIMONE_HOST": host})


def test_the_listening_address_comes_from_the_env_file(
    clean_environ: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env_file = write_env_file(tmp_path / ".env", {**REQUIRED, "SIMONE_HOST": "0.0.0.0"})
    assert load_settings_from_env(env_file=env_file).host == "0.0.0.0"
