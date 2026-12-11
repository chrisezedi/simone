"""The real services the card video job uses, built from the settings for the server's video
lane: Opus (the card plan, the photo and real-clip picks, the arrows and the AI checks),
OpenRouter (voice, transcript, Seedream AI images and Veo AI clips), HyperFrames (render),
FFmpeg (voice mix, photo shrinking), Wikimedia Commons (photos and real clips) and Pexels
(real clips, only when PEXELS_API_KEY is set). Building them makes no network call."""

import time
from collections.abc import Callable
from dataclasses import dataclass

from simone.config import HYPERFRAMES_VERSION, VIDEO_SCENE_PINS, VIDEO_VOICE, Settings
from simone.llm.client import LLMClient
from simone.pipeline.prompt_store import LangfusePromptSource
from simone.tracing import LangfuseVideoTracer
from simone.video.audio_mix import FFmpegAudioMixer
from simone.video.cards.make_card_video_job import (
    CARD_TRACE_NAME,
    CardVideoJobDeps,
    CardVideoTools,
)
from simone.video.cards.real_clip_sources import CommonsClipSource, PexelsClipSource
from simone.video.hyperframes_render import HyperFramesRenderer, hyperframes_command
from simone.video.media_checks import probe_media
from simone.video.openrouter_media_client import OpenRouterMediaClient
from simone.video.pexels_client import PexelsClient
from simone.video.wikimedia_client import WikimediaClient

__all__ = ["CardVideoServices", "connect_card_services"]


@dataclass(frozen=True)
class CardVideoServices:
    job_deps: CardVideoJobDeps
    # The Langfuse client sends traces in the background; this sends any still waiting.
    send_pending_traces_to_langfuse: Callable[[], None]


def connect_card_services(settings: Settings) -> CardVideoServices:
    # VIDEO_SCENE_PINS pins the card steps too (video_plan_cards, video_pick_photo,
    # video_place_arrow, video_check_arrow, video_check_ai_image).
    opus = LLMClient(settings, VIDEO_SCENE_PINS, tracing_enabled=True)
    media = OpenRouterMediaClient(settings.openrouter_api_key)
    commons = WikimediaClient()  # photos and real clips share its pacing
    tools = CardVideoTools(
        narrator=media,
        transcriber=media,
        llm=opus,
        prompts=LangfusePromptSource(opus.langfuse),
        renderer=HyperFramesRenderer(
            hyperframes_command(HYPERFRAMES_VERSION),
            time_limit_seconds=settings.render_time_limit_seconds,
        ),
        audio_mixer=FFmpegAudioMixer(),
        probe=probe_media,
        commons=commons,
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
        videos_dir=settings.videos_dir,
        video_work_dir=settings.video_work_dir,
        cost_limit_usd=settings.video_cost_limit_usd,
        clock=time.monotonic,
    )
    return CardVideoServices(job_deps=job_deps, send_pending_traces_to_langfuse=opus.flush)
