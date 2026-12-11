"""Voice and AI-picture calls. No network: an httpx2 MockTransport stands in for OpenRouter."""

import base64
import json
from dataclasses import dataclass, field
from pathlib import Path

import httpx2
import pytest

from simone.config import VIDEO_VOICE
from simone.costs import metered
from simone.video.openrouter_media_client import MediaCallError, OpenRouterMediaClient

API_KEY = "sk-or-test-SECRET"
JPEG = b"\xff\xd8\xff fake jpeg"
DATA_URL = "data:image/jpeg;base64," + base64.b64encode(JPEG).decode()

Reply = httpx2.Response | Exception


@dataclass
class Harness:
    replies: list[Reply]
    requests: list[httpx2.Request] = field(default_factory=list)
    sleeps: list[float] = field(default_factory=list)

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def body(self, index: int = 0) -> dict[str, object]:
        loaded: object = json.loads(self.requests[index].content)
        assert isinstance(loaded, dict)
        return loaded


def build(*replies: Reply) -> tuple[OpenRouterMediaClient, Harness]:
    harness = Harness(replies=list(replies))
    http = httpx2.Client(transport=httpx2.MockTransport(harness.handler))
    client = OpenRouterMediaClient(API_KEY, http_client=http, sleep=harness.sleeps.append)
    return client, harness


def picture_reply(
    url: str | None = DATA_URL, *, finish_reason: str = "stop", cost: float = 0.04
) -> httpx2.Response:
    images = [] if url is None else [{"type": "image_url", "image_url": {"url": url}}]
    body = {
        "choices": [{"finish_reason": finish_reason, "message": {"content": "", "images": images}}],
        "usage": {"cost": cost, "is_byok": False},
    }
    return httpx2.Response(200, json=body)


class TestVoice:
    def test_one_speech_call_asks_for_mp3_with_the_owners_voice(self) -> None:
        client, harness = build(
            httpx2.Response(200, content=b"ID3 mp3", headers={"content-type": "audio/mpeg"})
        )
        with metered() as meter:
            audio = client.speak("Hello there.", VIDEO_VOICE)
        assert audio == b"ID3 mp3"
        request = harness.requests[0]
        assert str(request.url) == "https://openrouter.ai/api/v1/audio/speech"
        assert harness.body() == {
            "model": "qwen/qwen-audio-3.1-tts-plus",
            "voice": "xunanchuan_v3.1",
            "input": "Hello there.",
            "instructions": VIDEO_VOICE.instructions,
            "response_format": "mp3",
        }
        assert meter.summary()["total"] == pytest.approx(12 * 0.00003)

    def test_a_busy_service_is_retried(self) -> None:
        client, harness = build(
            httpx2.Response(503, json={"error": {"message": "busy"}}),
            httpx2.Response(200, content=b"mp3", headers={"content-type": "audio/mpeg"}),
        )
        assert client.speak("Hi", VIDEO_VOICE) == b"mp3"
        assert harness.sleeps == [1.0]

    def test_a_refusal_is_not_retried_and_never_shows_the_key(self) -> None:
        client, harness = build(
            httpx2.Response(400, json={"error": {"message": f"too long {API_KEY}"}})
        )
        with pytest.raises(MediaCallError) as caught:
            client.speak("Hi", VIDEO_VOICE)
        assert caught.value.kind == "bad_request"
        assert API_KEY not in str(caught.value)
        assert len(harness.requests) == 1


TRANSCRIPTION_FIXTURE = Path(__file__).parent / "fixtures" / "openrouter_transcription_words.json"


def transcription_reply() -> httpx2.Response:
    """The real answer OpenRouter gave for a short spoken test clip (one paid call)."""
    return httpx2.Response(200, content=TRANSCRIPTION_FIXTURE.read_bytes())


class TestTranscription:
    def test_the_voice_is_sent_as_base64_asking_for_word_timestamps(self) -> None:
        client, harness = build(transcription_reply())
        client.transcribe_words(b"ID3 mp3 bytes", audio_format="mp3", model="openai/whisper")
        request = harness.requests[0]
        assert str(request.url) == "https://openrouter.ai/api/v1/audio/transcriptions"
        assert request.headers["authorization"] == f"Bearer {API_KEY}"
        assert harness.body() == {
            "model": "openai/whisper",
            "input_audio": {"data": base64.b64encode(b"ID3 mp3 bytes").decode(), "format": "mp3"},
            "language": "en",
            "response_format": "verbose_json",
            "timestamp_granularities": ["word"],
            "temperature": 0,
        }

    def test_each_word_comes_back_with_its_times_and_the_cost_is_metered(self) -> None:
        client, _ = build(transcription_reply())
        with metered() as meter:
            transcript = client.transcribe_words(b"mp3", audio_format="mp3", model="m")
        assert len(transcript.words) == 15
        first, second = transcript.words[0], transcript.words[1]
        assert (first.text, first.start) == ("In", 0.0)
        assert first.end == pytest.approx(0.18)
        assert second.text == "2023,"  # the leading space Whisper adds is dropped
        assert transcript.cost_usd == pytest.approx(2.734263e-05)
        assert meter.summary()["total"] == pytest.approx(2.734263e-05)

    def test_an_answer_without_word_timings_is_one_failed_try(self) -> None:
        client, harness = build(httpx2.Response(200, json={"text": "hello", "usage": {}}))
        with pytest.raises(MediaCallError) as caught:
            client.transcribe_words(b"mp3", audio_format="mp3", model="m")
        assert caught.value.kind == "empty"
        assert len(harness.requests) == 1

    def test_a_busy_service_is_retried_and_a_refusal_never_shows_the_key(self) -> None:
        client, harness = build(httpx2.Response(503), transcription_reply())
        assert len(client.transcribe_words(b"mp3", audio_format="mp3", model="m").words) == 15
        assert harness.sleeps == [1.0]
        client, _ = build(httpx2.Response(401, json={"error": {"message": API_KEY}}))
        with pytest.raises(MediaCallError) as caught:
            client.transcribe_words(b"mp3", audio_format="mp3", model="m")
        assert caught.value.kind == "auth"
        assert API_KEY not in str(caught.value)


def png_bytes(colour_type: int = 6) -> bytes:
    """A PNG signature and IHDR chunk, enough for the alpha check (colour type 6 = RGBA)."""
    ihdr = (1536).to_bytes(4, "big") + (2048).to_bytes(4, "big") + bytes([8, colour_type, 0, 0, 0])
    return b"\x89PNG\r\n\x1a\n" + (13).to_bytes(4, "big") + b"IHDR" + ihdr + b"\0\0\0\0"


def cutout_reply(data: bytes | None = None, *, cost: float = 0.02) -> httpx2.Response:
    picture = png_bytes() if data is None else data
    body = {
        "created": 1,
        "data": [{"b64_json": base64.b64encode(picture).decode(), "media_type": "image/png"}],
        "usage": {"cost": cost, "is_byok": False},
    }
    return httpx2.Response(200, json=body)


class TestCutout:
    def test_a_cutout_is_a_transparent_png_from_the_images_api(self) -> None:
        client, harness = build(cutout_reply())
        with metered() as meter:
            picture = client.make_cutout("a lion", model="bytedance-seed/seedream-5-5")
        assert picture.mime_type == "image/png"
        assert picture.cost_usd == 0.02
        assert meter.summary()["llm"] == pytest.approx(0.02)
        assert str(harness.requests[0].url).endswith("/images")
        body = harness.body()
        assert body["model"] == "bytedance-seed/seedream-5-5"
        assert body["background"] == "transparent"
        assert body["output_format"] == "png"
        assert body["response_format"] == "b64_json"
        assert body["aspect_ratio"] == "3:4"
        assert "input_references" not in body

    def test_a_version_sends_the_first_picture_as_its_reference(self) -> None:
        client, harness = build(cutout_reply())
        client.make_cutout(
            "a lioness", model="bytedance-seed/seedream-5-0-flash", reference_png=png_bytes()
        )
        references = harness.body()["input_references"]
        assert isinstance(references, list)
        assert references[0]["type"] == "image_url"
        assert references[0]["image_url"]["url"].startswith("data:image/png;base64,")

    def test_a_picture_with_no_see_through_pixels_is_a_failed_try(self) -> None:
        client, harness = build(cutout_reply(png_bytes(colour_type=2)))
        with pytest.raises(MediaCallError) as raised:
            client.make_cutout("a lion", model="bytedance-seed/seedream-5-5")
        assert raised.value.detail == "the picture has no see-through background"
        assert len(harness.requests) == 1

    def test_a_refused_request_is_not_retried(self) -> None:
        client, harness = build(httpx2.Response(400, json={"error": {"message": "bad"}}))
        with pytest.raises(MediaCallError):
            client.make_cutout("a lion", model="bytedance-seed/seedream-5-5")
        assert len(harness.requests) == 1

    def test_a_server_error_is_retried(self) -> None:
        client, harness = build(httpx2.Response(502), cutout_reply())
        client.make_cutout("a lion", model="bytedance-seed/seedream-5-5")
        assert len(harness.requests) == 2


class TestCardImage:
    def test_a_card_image_is_an_opaque_3_by_2_png_from_the_images_api(self) -> None:
        opaque_png = png_bytes(colour_type=2)
        client, harness = build(cutout_reply(opaque_png, cost=0.03))
        with metered() as meter:
            picture = client.make_card_image("a copper coil", model="bytedance-seed/seedream-5-5")
        assert picture.data == opaque_png
        assert picture.mime_type == "image/png"
        assert meter.summary()["llm"] == pytest.approx(0.03)
        assert str(harness.requests[0].url).endswith("/images")
        body = harness.body()
        assert body["model"] == "bytedance-seed/seedream-5-5"
        assert body["prompt"] == "a copper coil"
        assert body["aspect_ratio"] == "3:2"
        assert body["background"] == "opaque"
        assert body["output_format"] == "png"
        assert body["response_format"] == "b64_json"

    def test_an_answer_with_no_picture_is_a_failed_try(self) -> None:
        client, harness = build(httpx2.Response(200, json={"data": [], "usage": {"cost": 0}}))
        with pytest.raises(MediaCallError) as raised:
            client.make_card_image("a copper coil", model="bytedance-seed/seedream-5-5")
        assert raised.value.detail == "no picture in the answer"
        assert len(harness.requests) == 1

    def test_the_backdrop_request_is_unchanged(self) -> None:
        client, harness = build(cutout_reply(png_bytes(colour_type=2)))
        client.make_backdrop("a dam", model="bytedance-seed/seedream-5-5")
        assert harness.body() == {
            "model": "bytedance-seed/seedream-5-5",
            "prompt": "a dam",
            "aspect_ratio": "21:9",
            "resolution": "1.5K",
            "output_format": "png",
            "response_format": "b64_json",
        }


# --- AI card clips (the video API: start, check, download) ---------------------------------


class TestCardClips:
    def test_a_clip_is_started_silent_720p_wide_for_its_seconds(self) -> None:
        started = httpx2.Response(
            202, json={"id": "gen-vid-1", "polling_url": "https://x", "status": "pending"}
        )
        client, harness = build(started)
        job_id = client.start_card_clip("a cat on a sofa", model="google/veo-3.1-lite", seconds=6)
        assert job_id == "gen-vid-1"
        assert str(harness.requests[0].url).endswith("/videos")
        assert harness.body() == {
            "model": "google/veo-3.1-lite",
            "prompt": "a cat on a sofa",
            "duration": 6,
            "resolution": "720p",
            "aspect_ratio": "16:9",
            "generate_audio": False,
        }

    def test_a_refused_start_raises_without_the_key(self) -> None:
        client, _ = build(httpx2.Response(402, json={"error": {"message": "no credit"}}))
        with pytest.raises(MediaCallError) as raised:
            client.start_card_clip("a cat", model="google/veo-3.1-lite", seconds=4)
        assert raised.value.kind == "credits"
        assert API_KEY not in str(raised.value)

    def test_a_clip_still_being_made_is_working(self) -> None:
        client, harness = build(
            httpx2.Response(200, json={"id": "gen-vid-1", "status": "in_progress"})
        )
        state = client.card_clip_state("gen-vid-1")
        assert state.status == "working" and state.cost_usd is None
        assert str(harness.requests[0].url).endswith("/videos/gen-vid-1")

    def test_a_finished_clip_is_done_with_its_cost(self) -> None:
        done = {"id": "gen-vid-1", "status": "completed", "usage": {"cost": 0.12}}
        client, _ = build(httpx2.Response(200, json=done))
        state = client.card_clip_state("gen-vid-1")
        assert state.status == "done" and state.cost_usd == pytest.approx(0.12)

    @pytest.mark.parametrize("status", ["failed", "cancelled", "expired"])
    def test_a_clip_that_wasnt_made_has_failed_with_the_reason(self, status: str) -> None:
        failed = {"id": "gen-vid-1", "status": status, "error": "content policy"}
        client, _ = build(httpx2.Response(200, json=failed))
        state = client.card_clip_state("gen-vid-1")
        assert state.status == "failed" and state.detail == f"{status}: content policy"

    def test_the_finished_clip_is_downloaded(self) -> None:
        client, harness = build(
            httpx2.Response(200, content=b"mp4 bytes", headers={"content-type": "video/mp4"})
        )
        assert client.download_card_clip("gen-vid-1") == b"mp4 bytes"
        assert str(harness.requests[0].url).endswith("/videos/gen-vid-1/content?index=0")


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        ({"status": "failed", "error": {"message": "unsafe prompt"}}, "unsafe prompt"),
        ({"status": "failed", "status_detail": "moderation"}, "moderation"),
        ({"status": "expired"}, "no reason given"),
    ],
)
def test_a_failed_clip_reason_is_read_in_any_shape(reply: dict[str, object], reason: str) -> None:
    client, _ = build(httpx2.Response(200, json=reply))
    state = client.card_clip_state("gen-vid-1")
    assert state.status == "failed" and state.detail.endswith(reason)


def test_a_start_reply_padded_with_spaces_is_read() -> None:
    padded = b"\n" * 500 + b'{"id": "gen-vid-2", "status": "pending"}'
    client, _ = build(httpx2.Response(202, content=padded))
    assert client.start_card_clip("a cat", model="google/veo-3.1-lite", seconds=4) == "gen-vid-2"
