"""The real services the card video job uses, built from the settings for the server's video
lane: Opus (the card plan, the photo and real-clip picks, the arrows and the AI checks),
OpenRouter (voice, transcript, Seedream AI images and Veo AI clips), HyperFrames (render),
FFmpeg (voice mix, photo shrinking), Exa (finds the photos on Commons), Wikimedia Commons (photos
and real clips) and Pexels (real clips, only when PEXELS_API_KEY is set). Building them makes no
network call."""

import time
from collections.abc import Callable
from dataclasses import dataclass

from agents.video.audio_mix import FFmpegAudioMixer
from agents.video.cards.make_card_video_job import (
    CARD_TRACE_NAME,
    CardVideoJobDeps,
    CardVideoTools,
)
from agents.video.cards.photo_search import (
    EXA_PHOTO_SEARCH_USD,
    ExaFirstPhotoLibrary,
    ExaPhotoPages,
)
from agents.video.cards.real_clip_sources import CommonsClipSource, PexelsClipSource
from agents.video.hyperframes_render import HyperFramesRenderer, hyperframes_command
from agents.video.media_checks import probe_media
from agents.video.openrouter_media_client import OpenRouterMediaClient
from agents.video.pexels_client import PexelsClient
from agents.video.wikimedia_client import WikimediaClient
from core.config import HYPERFRAMES_VERSION, VIDEO_SCENE_PINS, VIDEO_VOICE, Settings
from core.finished_video_store import LocalFolderVideoStore
from core.llm.client import LLMClient
from core.prompt_source_choice import choose_prompt_source
from core.tracing import LangfuseVideoTracer

__all__ = ["CardVideoServices", "connect_card_services"]


@dataclass(frozen=True)
class CardVideoServices:
    job_deps: CardVideoJobDeps
    # The Langfuse client sends traces in the background; this sends any still waiting.
    send_pending_traces_to_langfuse: Callable[[], None]


def connect_card_services(settings: Settings) -> CardVideoServices:
    # VIDEO_SCENE_PINS pins the card steps too (video_plan_cards, video_pick_photo,
    # video_shortlist_photos,
    # video_place_arrow, video_check_arrow, video_check_ai_image).
    opus = LLMClient(settings, VIDEO_SCENE_PINS, tracing_enabled=True)
    media = OpenRouterMediaClient(settings.openrouter_api_key)
    commons = WikimediaClient()  # photos and real clips share its pacing
    tools = CardVideoTools(
        narrator=media,
        transcriber=media,
        llm=opus,
        prompts=choose_prompt_source(settings, opus.langfuse),
        renderer=HyperFramesRenderer(
            hyperframes_command(HYPERFRAMES_VERSION),
            time_limit_seconds=settings.render_time_limit_seconds,
        ),
        audio_mixer=FFmpegAudioMixer(),
        probe=probe_media,
        commons=ExaFirstPhotoLibrary(commons, ExaPhotoPages(settings.exa_api_key)),
        photo_search_usd=EXA_PHOTO_SEARCH_USD,
        image_maker=media,
        clip_maker=media,
        real_clip_sources=[
            CommonsClipSource(commons),
            *(
                [PexelsClipSource(PexelsClient(settings.pexels_api_key))]
                if settings.pexels_api_key
                else []
            ),
        ],
    )
    job_deps = CardVideoJobDeps(
        tools=tools,
        # Opus's calls share this Langfuse client, so they nest under the video's trace.
        tracer=LangfuseVideoTracer(opus.langfuse, trace_name=CARD_TRACE_NAME),
        voice=VIDEO_VOICE,
        video_store=LocalFolderVideoStore(settings.videos_dir),
        video_work_dir=settings.video_work_dir,
        cost_limit_usd=settings.video_cost_limit_usd,
        clock=time.monotonic,
    )
    return CardVideoServices(job_deps=job_deps, send_pending_traces_to_langfuse=opus.flush)
