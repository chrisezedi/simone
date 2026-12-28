"""Settings read once from the environment, plus the model pins (constants, not environment).

Values come from the process environment first, then a ``.env`` file in the working directory
(read by pydantic-settings), so ``uv run simone`` / ``uv run pytest`` need no ``--env-file``.
"""

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

from core.db.briefs_repo import Pins, StepPin

DEFAULT_MAX_CONCURRENT_RUNS = 2
# The video agent's folders (ADRs 0035, 0038): finished videos go to the video library in
# Simone's own folder (``core.finished_video_store``), not Downloads, which macOS can stop the
# server reading; the owner takes a copy with Download. Each video's working folder sits beside
# it, one subfolder per brief.
SIMONE_APP_FOLDER = Path.home() / "Library" / "Application Support" / "Simone"
DEFAULT_VIDEOS_DIR = SIMONE_APP_FOLDER / "videos"
DEFAULT_VIDEO_WORK_DIR = SIMONE_APP_FOLDER / "video-work"
# The optional music library (Incompetech tracks and their tracks.json); without it, videos are
# made without music.
DEFAULT_MUSIC_DIR = SIMONE_APP_FOLDER / "music"
# How long one HyperFrames render may take before it is stopped.
DEFAULT_RENDER_TIME_LIMIT_SECONDS = 15 * 60
# The most one video may spend, across everything it calls (ADR 0048).
DEFAULT_VIDEO_COST_LIMIT_USD = 4.0
# One run of a video gives up after this long ("Took too long at <step>"); each run gets a
# fresh hour, and a saved chapter isn't written again.
VIDEO_ATTEMPT_TIME_LIMIT_SECONDS = 60 * 60
MOST_VIDEO_COST_LIMIT_USD = 100.0
DEFAULT_PORT = 8000
# The addresses the server may listen on (SIMONE_HOST). Simone has no login, so the default is
# this computer only. 0.0.0.0 is for inside a container, whose published port is what's limited.
ListeningHost = Literal["127.0.0.1", "0.0.0.0"]
DEFAULT_HOST: ListeningHost = "127.0.0.1"
# The board at Vite's default dev address, by name or by IP (CORS matches origins exactly).
# Hosting it elsewhere is a settings change.
DEFAULT_CORS_ORIGINS = ("http://localhost:5173", "http://127.0.0.1:5173")

# The factual-accuracy (M3) judge: an Anthropic model (owner), a different family from the
# writer (OpenAI) and the reviewer (Gemini). Sonnet vs Opus is settled by agreement with the
# owner's grades. Shared by the pipeline's gate (PINS) and calibration (JUDGE_PINS), so the two
# cannot drift apart.
JUDGE_TRUE_PIN = StepPin(
    model="anthropic/claude-sonnet-5.5", provider="anthropic", reasoning_effort="medium"
)

# The tested judge wording is locked here, next to its model (ADR 0012). The app runs
# ``prompts/judge-true.md``, which a test holds to that wording (with Langfuse on, the
# ``production`` prompt must equal the file). This is the Langfuse version holding the same
# wording, which calibration and the stress dataset command fetch by number. Change the file or
# this number only after the candidate's calibration meets the thresholds below.
JUDGE_TRUE_PROMPT_VERSION = 1

# Copied into briefs.pins on every run. Writer steps are pinned to provider "openai"
# (build note L6). ``judge_true`` is the judges gate's factual-accuracy judge.
PINS = Pins(
    steps={
        "plan": StepPin(model="openai/gpt-6-luna", provider="openai"),
        # Choosing the angle question and writing the searches aimed at it: planning work, on
        # the plan step's model.
        "choose_angle": StepPin(model="openai/gpt-6-luna", provider="openai"),
        "target_queries": StepPin(model="openai/gpt-6-luna", provider="openai"),
        # The second research's searches are written like the first ones. The leading answer that
        # guides them and the main answer are both chosen like the brief is written.
        "enriching_queries": StepPin(model="openai/gpt-6-luna", provider="openai"),
        "choose_main_answer": StepPin(
            model="openai/gpt-6.2-sol", provider="openai", reasoning_effort="medium"
        ),
        "extract": StepPin(model="openai/gpt-6-luna", provider="openai"),
        "cross_check": StepPin(
            model="openai/gpt-6.2-sol", provider="openai", reasoning_effort="medium"
        ),
        "synthesize": StepPin(
            model="openai/gpt-6.2-sol", provider="openai", reasoning_effort="medium"
        ),
        # The reviewer is a different family from the writer, so it doesn't review its own
        # model's work (owner decision 2026-11-24). Judges will use Anthropic models.
        # Pinned to Google's global Vertex endpoint: on 2026-12-16 OpenRouter served this model
        # only there (the step failed with a 404 when pinned to ``google-ai-studio``).
        "reflect": StepPin(
            model="google/gemini-4-argon",
            provider="google-vertex/global",
            reasoning_effort="medium",
        ),
        "judge_true": JUDGE_TRUE_PIN,
    },
    embedding_model="openai/text-embedding-3-small",
    exa={"type": "auto", "num_results": 5, "max_characters": 20000},
)

# The M3 judge on its own (calibration, and the gate's Exa settings). Its Exa search is smaller
# than Simone's: 5 results of up to 4,000 characters.
JUDGE_PINS = Pins(
    steps={"judge_true": JUDGE_TRUE_PIN},
    exa={"type": "auto", "num_results": 5, "max_characters": 4000},
)

# The scriptwriter (a separate agent fed by Simone's gated briefs): one step, ``write_script``,
# on Claude Opus 5.5: the owner ranked its script first in a blind test of four models on one
# topic (2026-12-16). It runs through OpenRouter on the owner's own Anthropic key (BYOK).
# Kept apart from PINS on purpose: PINS is copied into briefs.pins on every Simone run, and the
# scriptwriter's model never produced a brief.
SCRIPTWRITER_PINS = Pins(
    steps={
        "write_script": StepPin(
            model="anthropic/claude-opus-5.5", provider="anthropic", reasoning_effort="medium"
        ),
    },
)

# The publisher (writes a video's title and description for its post): one step, ``write_post``,
# on the same model as the scriptwriter. Kept apart from PINS like SCRIPTWRITER_PINS: PINS is
# copied into briefs.pins on every Simone run, and the publisher's model never produced a brief.
PUBLISHER_PINS = Pins(
    steps={
        "write_post": SCRIPTWRITER_PINS.steps["write_script"],
    },
)

# The scriptwriter's judges (ADR 0028): one step per judge, so each judge's cost and model show
# separately in Langfuse. All are Anthropic, on the same pin as the M3 judge. The scriptwriter is
# Anthropic too since 2026-12-16, so these judges now grade their own family's work: check them
# against the owner's grades before trusting their scores on new scripts. Kept apart from PINS
# like SCRIPTWRITER_PINS: PINS is copied into briefs.pins on every Simone run, and these judges
# never touch a brief.
SCRIPT_JUDGE_PINS = Pins(
    steps={
        "judge_easy_to_understand": JUDGE_TRUE_PIN,
        "judge_hook_grabs_attention": JUDGE_TRUE_PIN,
        "judge_ending_pays_off_hook": JUDGE_TRUE_PIN,
        "judge_script_grounding": JUDGE_TRUE_PIN,
    },
)

# The voice is transcribed with word timings to time the frames and captions (ADR 0037).
VIDEO_TRANSCRIPTION_MODEL = "openai/whisper-large-v3-turbo"
# HyperFrames renders the video; it is run with npx at this exact version, never installed.
HYPERFRAMES_VERSION = "0.9.58"


@dataclass(frozen=True)
class ModelPrice:
    """A model's list price in US dollars per million tokens."""

    input_usd_per_million: float
    output_usd_per_million: float


# Card videos (ADR 0056): Opus 5.5 plans the cards and checks pictures, through OpenRouter on
# the owner's own Anthropic key (BYOK).
VIDEO_SCENE_MODEL = "anthropic/claude-opus-5.5"
VIDEO_SCENE_PINS = Pins(
    steps={
        # The card plan, and each card's photo pick.
        "video_plan_cards": StepPin(
            model=VIDEO_SCENE_MODEL, provider="anthropic", reasoning_effort="medium"
        ),
        "video_pick_photo": StepPin(
            model=VIDEO_SCENE_MODEL, provider="anthropic", reasoning_effort="low"
        ),
        # The photos worth a closer look, from a long list of titles.
        "video_shortlist_photos": StepPin(
            model=VIDEO_SCENE_MODEL, provider="anthropic", reasoning_effort="low"
        ),
        # The arrow on a photo card: the tip's point, then a check of the marked tip (vision).
        "video_place_arrow": StepPin(
            model=VIDEO_SCENE_MODEL, provider="anthropic", reasoning_effort="low"
        ),
        "video_check_arrow": StepPin(
            model=VIDEO_SCENE_MODEL, provider="anthropic", reasoning_effort="low"
        ),
        # The check of a card's AI image before it is shown (vision).
        "video_check_ai_image": StepPin(
            model=VIDEO_SCENE_MODEL, provider="anthropic", reasoning_effort="low"
        ),
        # The pick of a card's real video clip (Commons or Pexels) from stills of each (vision).
        "video_pick_real_clip": StepPin(
            model=VIDEO_SCENE_MODEL, provider="anthropic", reasoning_effort="low"
        ),
        # The check of a card's AI video clip, from three of its frames (vision).
        "video_check_ai_clip": StepPin(
            model=VIDEO_SCENE_MODEL, provider="anthropic", reasoning_effort="low"
        ),
        # The animated diagram of a card that explains something no camera could film (vision,
        # when it looks at its own drawing).
        "video_draw_diagram": StepPin(
            model=VIDEO_SCENE_MODEL, provider="anthropic", reasoning_effort="medium"
        ),
    }
)
# Opus 5.5's list price (OpenRouter catalog, checked 2026-12-06), used for the cost limit's
# worst case before each call.
VIDEO_OPUS_PRICE = ModelPrice(input_usd_per_million=4, output_usd_per_million=20)
# AI images for cards (OpenRouter images API): Seedream 5.5. 5.0 Flash made the old 3D videos'
# other looks of a picture; its name stays so their stored credits still read. Prices per
# picture, live-checked 2026-12-06; the worst case is the 5.5 high-resolution price.
SEEDREAM_FIRST_MODEL = "bytedance-seed/seedream-5-5"
SEEDREAM_VERSION_MODEL = "bytedance-seed/seedream-5-0-flash"
SEEDREAM_MODEL_NAMES = {
    SEEDREAM_FIRST_MODEL: "Seedream 5.5",
    SEEDREAM_VERSION_MODEL: "Seedream 5.0 Flash",
}
SEEDREAM_WORST_CASE_USD = 0.035

# AI video clips for editorial-stack cards (OpenRouter's video API). Veo 3.1 Lite, silent, 720p:
# $0.03 a second (OpenRouter's video model list, live-checked 2026-12-10: a 4 s clip cost $0.12
# and took about 3 minutes). It makes clips of 4, 6 or 8 seconds.
AI_CLIP_MODEL = "google/veo-3.1-lite"
AI_CLIP_MODEL_NAMES = {AI_CLIP_MODEL: "Veo 3.1 Lite"}
AI_CLIP_USD_PER_SECOND = 0.03
AI_CLIP_SECOND_CHOICES = (4, 6, 8)
# What one run may spend on clips (remakes included): about eight 4 s clips. The photo picks,
# arrows and checks after them keep room under the video's cost limit.
AI_CLIP_MOST_USD_PER_RUN = 1.20

# Every prompt the card video uses (ADR 0056). One job fetches and checks them all before its
# first paid step.
VIDEO_CARD_PROMPT_NAMES: tuple[str, ...] = (
    "video/plan_cards",
    "video/draw_diagram",
    "video/pick_photo",
    "video/shortlist_photos",
    "video/place_arrow",
    "video/check_arrow",
    "video/check_ai_image",
    "video/check_ai_clip",
    "video/pick_real_clip",
)


@dataclass(frozen=True)
class VideoVoice:
    """The narrator: one OpenRouter text-to-speech call per video (owner, 2026-12-03)."""

    model: str
    voice: str
    instructions: str  # sent although the provider may ignore it (research, contradiction 6)
    price_per_character_usd: float  # TTS returns no usage, so its cost is characters x price
    name_in_credits: str


VIDEO_VOICE = VideoVoice(
    model="qwen/qwen-audio-3.1-tts-plus",
    voice="xunanchuan_v3.1",
    instructions=(
        "A warm, calm female narrator for a short science video, in natural American English. "
        "Statements end with a falling tone."
    ),
    price_per_character_usd=0.00003,
    name_in_credits="Qwen Audio 3.1 TTS Plus",
)

# Jev (TypeSafe, via OpenRouter's Decisions API): used by the M2 eval to judge whether a passage
# backs a fact.
# A constant rather than a Pins field, so the stored briefs.pins shape does not change.
JEV_MODEL = "typesafe/jev-1.14"

# Reliability thresholds for every judge (owner, 2026-11-26): a judge is trusted
# only while it agrees with the owner's grades at least this often and, over repeated runs, changes
# its verdict on at most this share of facts.
JUDGE_MIN_AGREEMENT = 0.95
JUDGE_MAX_FLIP_RATE = 0.05
# ADR 0027: the fewest fails a scriptwriter judge's test set needs before the judge can be trusted
# (the owner expects to raise it).
SCRIPT_JUDGE_MIN_FAILS = 5
# The bars a scriptwriter judge's test run is read against: the share of the answer key's fails
# it catches and of its passes it keeps. Below 10 fails, 90% means every fail.
SCRIPT_JUDGE_MIN_FAILS_CAUGHT = 0.90
SCRIPT_JUDGE_MIN_PASSES_KEPT = 0.90
# ADR 0027: the final check runs a judge this many times on every script of its set. A script
# flips when its answers are not all the same; a judge is trusted only while at most this share
# of scripts flip (owner, 2026-12-02: the same measure and bar as Simone's JUDGE_MAX_FLIP_RATE).
SCRIPT_JUDGE_FINAL_CHECK_RUNS = 5
SCRIPT_JUDGE_MAX_FLIP_RATE = 0.05


@dataclass(frozen=True)
class LockedScriptJudge:
    """A scriptwriter judge that passed its final check (ADR 0028): the exact prompt version,
    model and test set it passed on. ``fails_in_test_set`` below ``SCRIPT_JUDGE_MIN_FAILS``
    means it is "trusted on few fails"."""

    prompt_version: int
    model: str
    reasoning_effort: str
    test_set: int
    fails_in_test_set: int


# The trusted scriptwriter judges, by judge name. A judge missing here is untrusted and doesn't
# run in experiments. An entry is added (or its version changed) only in a commit, after a final
# check says trusted; the check prints the entry to paste. Its model and reasoning must match
# the judge's step in SCRIPT_JUDGE_PINS (checked by agents.scriptwriter.script_judges'
# find_locked_judge_problems).
LOCKED_SCRIPT_JUDGES: dict[str, LockedScriptJudge] = {
    # Trusted 2026-12-02 by final check 'hook-judge-v3': 11 of 11 fails caught, 9 of 10 passes
    # kept, 0 of 21 flipped.
    "hook_grabs_attention": LockedScriptJudge(
        prompt_version=3,
        model="anthropic/claude-sonnet-5.5",
        reasoning_effort="medium",
        test_set=3,
        fails_in_test_set=11,
    ),
}


class ConfigError(Exception):
    """Raised at startup for a missing or invalid variable. Names the variable, never its value."""


@dataclass(frozen=True)
class LangfuseKeys:
    """The three values that connect to one Langfuse project."""

    public_key: str
    secret_key: str
    base_url: str


@dataclass(frozen=True)
class Settings:
    openrouter_api_key: str
    exa_api_key: str
    # All three are set, or (only with local prompts) none of them: see ``find_langfuse_keys``.
    langfuse_public_key: str | None
    langfuse_secret_key: str | None
    langfuse_base_url: str | None
    database_url: str
    test_database_url: str | None
    max_concurrent_runs: int
    port: int
    # Passed to Langfuse explicitly, so it is read from .env like everything else.
    langfuse_tracing_environment: str | None = None
    # Browser origins allowed to call the API (CORS); comma-separated in SIMONE_CORS_ORIGINS.
    cors_origins: tuple[str, ...] = DEFAULT_CORS_ORIGINS
    # Where finished videos are saved (SIMONE_VIDEOS_DIR) and where each video's working folder
    # lives while it is made (SIMONE_VIDEO_WORK_DIR).
    videos_dir: Path = DEFAULT_VIDEOS_DIR
    video_work_dir: Path = DEFAULT_VIDEO_WORK_DIR
    # The optional music library (SIMONE_MUSIC_DIR).
    music_dir: Path = DEFAULT_MUSIC_DIR
    render_time_limit_seconds: int = DEFAULT_RENDER_TIME_LIMIT_SECONDS
    # The most one video may spend (SIMONE_VIDEO_COST_LIMIT_USD).
    video_cost_limit_usd: float = DEFAULT_VIDEO_COST_LIMIT_USD
    # Pexels (PEXELS_API_KEY, free): real video clips for cards. None skips them.
    pexels_api_key: str | None = None
    # YouTube login (YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET): both optional; without them the
    # Connected accounts page names what is missing. The secret never shows when printed.
    youtube_client_id: str | None = None
    youtube_client_secret: str | None = field(default=None, repr=False)
    # Tests only (SIMONE_PRETEND_YOUTUBE_URL): the address of the pretend Google and YouTube.
    pretend_youtube_url: str | None = None
    # Instagram (INSTAGRAM_ACCESS_TOKEN): optional; without it the Connected accounts page names
    # what is missing. The token never shows when printed.
    instagram_access_token: str | None = field(default=None, repr=False)
    # Tests only (SIMONE_PRETEND_INSTAGRAM_URL): the address of the pretend Instagram.
    pretend_instagram_url: str | None = None
    # SIMONE_USE_LOCAL_PROMPTS: read prompts from the repository's ``prompts/`` folder instead of
    # Langfuse, which then isn't needed at all.
    use_local_prompts: bool = False
    # The address the server listens on (SIMONE_HOST).
    host: ListeningHost = DEFAULT_HOST

    def find_langfuse_keys(self) -> LangfuseKeys | None:
        """The Langfuse connection, or ``None`` when Simone runs without one."""
        if (
            self.langfuse_public_key is None
            or self.langfuse_secret_key is None
            or self.langfuse_base_url is None
        ):
            return None
        return LangfuseKeys(
            public_key=self.langfuse_public_key,
            secret_key=self.langfuse_secret_key,
            base_url=self.langfuse_base_url,
        )


def require_langfuse_keys(settings: Settings) -> LangfuseKeys:
    """The Langfuse connection, for a command that can't work without it; raises ``ConfigError``
    naming the first missing variable."""
    keys = settings.find_langfuse_keys()
    if keys is not None:
        return keys
    if settings.langfuse_public_key is None:
        raise _missing_variable("LANGFUSE_PUBLIC_KEY")
    if settings.langfuse_secret_key is None:
        raise _missing_variable("LANGFUSE_SECRET_KEY")
    raise _missing_variable("LANGFUSE_BASE_URL")


# The only shape a pretend server's address may have: this machine, a port, nothing after it.
_PRETEND_ADDRESS_PATTERN = re.compile(r"http://(?:127\.0\.0\.1|localhost):([0-9]{1,5})/?")


def _clean(raw: str) -> str:
    """Trim whitespace and one pair of matching surrounding quotes (``.env`` style)."""
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1].strip()
    return value


def _optional(environ: Mapping[str, str], name: str) -> str | None:
    value = _clean(environ.get(name, ""))
    return value or None


def _missing_variable(name: str) -> ConfigError:
    return ConfigError(f"missing required environment variable {name}")


def _required(environ: Mapping[str, str], name: str) -> str:
    value = _optional(environ, name)
    if value is None:
        raise _missing_variable(name)
    return value


def _true_or_false(environ: Mapping[str, str], name: str) -> bool:
    """``true`` or ``false``, exactly; not set means ``false``."""
    raw = _optional(environ, name)
    if raw is None or raw == "false":
        return False
    if raw == "true":
        return True
    raise ConfigError(f"{name} must be true or false")


def _listening_host(environ: Mapping[str, str], name: str) -> ListeningHost:
    raw = _optional(environ, name)
    if raw is None or raw == "127.0.0.1":
        return DEFAULT_HOST
    if raw == "0.0.0.0":
        return "0.0.0.0"
    raise ConfigError(f"{name} must be 127.0.0.1 or 0.0.0.0")


def _langfuse_values(
    environ: Mapping[str, str], *, use_local_prompts: bool
) -> tuple[str | None, str | None, str | None]:
    """The public key, secret key and base URL. With local prompts all three may be left out,
    but setting only some of them is a mistake, so the missing one is named."""
    names = ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL")
    if use_local_prompts and all(_optional(environ, name) is None for name in names):
        return None, None, None
    public_key, secret_key, base_url = (_required(environ, name) for name in names)
    return public_key, secret_key, base_url


def _int(environ: Mapping[str, str], name: str, default: int, *, minimum: int, maximum: int) -> int:
    raw = _optional(environ, name)
    if raw is None:
        return default
    try:
        number = int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be an integer between {minimum} and {maximum}") from None
    if not minimum <= number <= maximum:
        raise ConfigError(f"{name} must be an integer between {minimum} and {maximum}")
    return number


def _dollars(environ: Mapping[str, str], name: str, default: float, *, most: float) -> float:
    """An amount of money above 0 and at most ``most`` US dollars."""
    raw = _optional(environ, name)
    if raw is None:
        return default
    message = f"{name} must be an amount of US dollars above 0 and at most {most:g}"
    try:
        amount = float(raw)
    except ValueError:
        raise ConfigError(message) from None
    if not math.isfinite(amount) or not 0 < amount <= most:
        raise ConfigError(message)
    return amount


def _origins(environ: Mapping[str, str], name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = _optional(environ, name)
    if raw is None:
        return default
    origins = tuple(_clean(part).rstrip("/") for part in raw.split(",") if _clean(part))
    if not origins or not all(o.startswith(("http://", "https://")) for o in origins):
        raise ConfigError(f"{name} must be a comma-separated list of http(s) origins")
    return origins


def _pretend_address(environ: Mapping[str, str], name: str) -> str | None:
    """A local pretend-server address like ``http://127.0.0.1:8002`` (a trailing slash is
    trimmed); anything else, such as a path, query, user info or another host, is refused."""
    raw = _optional(environ, name)
    if raw is None:
        return None
    match = _PRETEND_ADDRESS_PATTERN.fullmatch(raw)
    if match is None or not 1 <= int(match.group(1)) <= 65_535:
        raise ConfigError(f"{name} must be http://127.0.0.1:<port> or http://localhost:<port>")
    return raw.removesuffix("/")


def _folder(environ: Mapping[str, str], name: str, default: Path) -> Path:
    raw = _optional(environ, name)
    return default if raw is None else Path(raw).expanduser()


def load_settings(environ: Mapping[str, str]) -> Settings:
    """Read settings from ``environ``; raise ``ConfigError`` naming the first bad variable."""
    openrouter_api_key = _required(environ, "OPENROUTER_API_KEY")
    exa_api_key = _required(environ, "EXA_API_KEY")
    use_local_prompts = _true_or_false(environ, "SIMONE_USE_LOCAL_PROMPTS")
    langfuse_public_key, langfuse_secret_key, langfuse_base_url = _langfuse_values(
        environ, use_local_prompts=use_local_prompts
    )
    return Settings(
        openrouter_api_key=openrouter_api_key,
        exa_api_key=exa_api_key,
        use_local_prompts=use_local_prompts,
        langfuse_public_key=langfuse_public_key,
        langfuse_secret_key=langfuse_secret_key,
        langfuse_base_url=langfuse_base_url,
        database_url=_required(environ, "DATABASE_URL"),
        test_database_url=_optional(environ, "TEST_DATABASE_URL"),
        max_concurrent_runs=_int(
            environ,
            "SIMONE_MAX_CONCURRENT_RUNS",
            DEFAULT_MAX_CONCURRENT_RUNS,
            minimum=1,
            maximum=1_000,
        ),
        port=_int(environ, "SIMONE_PORT", DEFAULT_PORT, minimum=1, maximum=65_535),
        host=_listening_host(environ, "SIMONE_HOST"),
        langfuse_tracing_environment=_optional(environ, "LANGFUSE_TRACING_ENVIRONMENT"),
        cors_origins=_origins(environ, "SIMONE_CORS_ORIGINS", DEFAULT_CORS_ORIGINS),
        videos_dir=_folder(environ, "SIMONE_VIDEOS_DIR", DEFAULT_VIDEOS_DIR),
        video_work_dir=_folder(environ, "SIMONE_VIDEO_WORK_DIR", DEFAULT_VIDEO_WORK_DIR),
        music_dir=_folder(environ, "SIMONE_MUSIC_DIR", DEFAULT_MUSIC_DIR),
        render_time_limit_seconds=_int(
            environ,
            "SIMONE_RENDER_TIME_LIMIT_SECONDS",
            DEFAULT_RENDER_TIME_LIMIT_SECONDS,
            minimum=1,
            maximum=24 * 60 * 60,
        ),
        video_cost_limit_usd=_dollars(
            environ,
            "SIMONE_VIDEO_COST_LIMIT_USD",
            DEFAULT_VIDEO_COST_LIMIT_USD,
            most=MOST_VIDEO_COST_LIMIT_USD,
        ),
        pexels_api_key=_optional(environ, "PEXELS_API_KEY"),
        youtube_client_id=_optional(environ, "YOUTUBE_CLIENT_ID"),
        youtube_client_secret=_optional(environ, "YOUTUBE_CLIENT_SECRET"),
        pretend_youtube_url=_pretend_address(environ, "SIMONE_PRETEND_YOUTUBE_URL"),
        instagram_access_token=_optional(environ, "INSTAGRAM_ACCESS_TOKEN"),
        pretend_instagram_url=_pretend_address(environ, "SIMONE_PRETEND_INSTAGRAM_URL"),
    )


ENV_FILE = Path(".env")

EnvName = Literal[
    "OPENROUTER_API_KEY",
    "EXA_API_KEY",
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
    "LANGFUSE_BASE_URL",
    "DATABASE_URL",
    "TEST_DATABASE_URL",
    "SIMONE_MAX_CONCURRENT_RUNS",
    "SIMONE_PORT",
    "LANGFUSE_TRACING_ENVIRONMENT",
    "SIMONE_CORS_ORIGINS",
    "SIMONE_VIDEOS_DIR",
    "SIMONE_VIDEO_WORK_DIR",
    "SIMONE_MUSIC_DIR",
    "SIMONE_RENDER_TIME_LIMIT_SECONDS",
    "SIMONE_VIDEO_COST_LIMIT_USD",
    "PEXELS_API_KEY",
    "YOUTUBE_CLIENT_ID",
    "YOUTUBE_CLIENT_SECRET",
    "SIMONE_PRETEND_YOUTUBE_URL",
    "INSTAGRAM_ACCESS_TOKEN",
    "SIMONE_PRETEND_INSTAGRAM_URL",
    "SIMONE_USE_LOCAL_PROMPTS",
    "SIMONE_HOST",
]


class _RawEnvironment(BaseSettings):
    """Raw strings for every Simone variable: process environment first, then the ``.env`` file.

    No validation here; ``load_settings`` stays the single place for rules and error messages.
    """

    model_config = SettingsConfigDict(
        env_file=ENV_FILE, env_file_encoding="utf-8", case_sensitive=False, extra="ignore"
    )

    openrouter_api_key: str | None = None
    exa_api_key: str | None = None
    langfuse_public_key: str | None = None
    langfuse_secret_key: str | None = None
    langfuse_base_url: str | None = None
    database_url: str | None = None
    test_database_url: str | None = None
    simone_max_concurrent_runs: str | None = None
    simone_port: str | None = None
    langfuse_tracing_environment: str | None = None
    simone_cors_origins: str | None = None
    simone_videos_dir: str | None = None
    simone_video_work_dir: str | None = None
    simone_music_dir: str | None = None
    simone_render_time_limit_seconds: str | None = None
    simone_video_cost_limit_usd: str | None = None
    pexels_api_key: str | None = None
    youtube_client_id: str | None = None
    youtube_client_secret: str | None = None
    simone_pretend_youtube_url: str | None = None
    instagram_access_token: str | None = None
    simone_pretend_instagram_url: str | None = None
    simone_use_local_prompts: str | None = None
    simone_host: str | None = None

    def as_environ(self) -> dict[str, str]:
        values = self.model_dump().items()
        return {name.upper(): value for name, value in values if value is not None}


def _read_raw(env_file: Path | None) -> dict[str, str]:
    return _RawEnvironment(_env_file=env_file).as_environ()


def load_settings_from_env(*, env_file: Path | None = ENV_FILE) -> Settings:
    """Load settings from the process environment and ``env_file`` (environment wins)."""
    return load_settings(_read_raw(env_file))


def read_env_value(name: EnvName, *, env_file: Path | None = ENV_FILE) -> str | None:
    """One variable from the process environment or ``env_file``, cleaned; ``None`` if unset."""
    return _optional(_read_raw(env_file), name)
