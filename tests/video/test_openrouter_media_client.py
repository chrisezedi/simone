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


class TestAiPicture:
    def test_a_picture_is_asked_for_as_9_16_and_decoded(self) -> None:
        client, harness = build(picture_reply())
        with metered() as meter:
            picture = client.make_picture("A cat", "google/gemini-nano-banana-2.1")
        assert (picture.data, picture.mime_type, picture.cost_usd) == (JPEG, "image/jpeg", 0.04)
        assert meter.summary()["total"] == 0.04
        body = harness.body()
        assert body["model"] == "google/gemini-nano-banana-2.1"
        assert body["modalities"] == ["image", "text"]
        assert body["image_config"] == {"aspect_ratio": "9:16"}
        assert harness.requests[0].headers["authorization"] == f"Bearer {API_KEY}"

    def test_an_answer_with_no_picture_is_one_failed_try(self) -> None:
        client, harness = build(picture_reply(None))
        with pytest.raises(MediaCallError) as caught:
            client.make_picture("A cat", "m")
        assert caught.value.kind == "empty"
        assert len(harness.requests) == 1

    def test_a_content_filter_is_a_refusal(self) -> None:
        client, _ = build(picture_reply(None, finish_reason="content_filter"))
        with pytest.raises(MediaCallError) as caught:
            client.make_picture("A cat", "m")
        assert caught.value.kind == "refusal"

    def test_timeouts_are_retried_with_the_shared_rules(self) -> None:
        client, harness = build(httpx2.ReadTimeout("slow"), httpx2.Response(502), picture_reply())
        assert client.make_picture("A cat", "m").data == JPEG
        assert harness.sleeps == [1.0, 4.0]

    def test_a_broken_data_url_is_not_a_picture(self) -> None:
        client, _ = build(picture_reply("data:image/jpeg;base64,@@@"))
        with pytest.raises(MediaCallError):
            client.make_picture("A cat", "m")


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
