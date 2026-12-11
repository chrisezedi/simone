"""The Pexels client: wide-video search with the card's MP4, downloads, and failures that skip
real clips instead of failing the video."""

import httpx2
import pytest

from agents.video.pexels_client import PexelsClient, PexelsUnavailableError

KEY = "pexels-test-key"


def video(video_id: int = 1, **changes: object) -> dict[str, object]:
    found: dict[str, object] = {
        "id": video_id,
        "url": f"https://www.pexels.com/video/a-cat-sleeping-on-a-sofa-{video_id}/",
        "image": f"https://images.pexels.com/videos/{video_id}/still.jpeg",
        "duration": 12,
        "width": 3840,
        "height": 2160,
        "user": {"name": "Jane  Doe", "url": "https://www.pexels.com/@jane"},
        "video_files": [
            {"file_type": "video/mp4", "width": 3840, "height": 2160, "link": "https://v/4k.mp4"},
            {"file_type": "video/mp4", "width": 1280, "height": 720, "link": "https://v/hd.mp4"},
            {"file_type": "video/mp4", "width": 640, "height": 360, "link": "https://v/sd.mp4"},
            {"file_type": "application/x-mpegURL", "width": None, "link": "https://v/hls"},
        ],
    }
    found.update(changes)
    return found


def client(*replies: httpx2.Response) -> tuple[PexelsClient, list[httpx2.Request]]:
    seen: list[httpx2.Request] = []
    queue = list(replies)

    def answer(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return queue.pop(0)

    http = httpx2.Client(transport=httpx2.MockTransport(answer))
    return PexelsClient(KEY, http_client=http, sleep=lambda seconds: None), seen


def test_a_search_asks_for_wide_videos_with_the_key() -> None:
    pexels, seen = client(httpx2.Response(200, json={"videos": [video()]}))
    found = pexels.search_videos("cat on sofa")
    assert seen[0].headers["Authorization"] == KEY
    assert seen[0].url.params["query"] == "cat on sofa"
    assert seen[0].url.params["orientation"] == "landscape"
    [one] = found
    assert one.file_url == "https://v/hd.mp4"  # the MP4 closest to 1280 px wide
    assert one.creator == "Jane Doe"
    assert one.description == "a cat sleeping on a sofa"
    assert one.seconds == 12


def test_a_video_without_a_fitting_mp4_is_left_out() -> None:
    only_4k = video(
        2,
        video_files=[{"file_type": "video/mp4", "width": 3840, "link": "https://v/4k.mp4"}],
    )
    pexels, _ = client(httpx2.Response(200, json={"videos": [only_4k, video(3)]}))
    assert [one.video_id for one in pexels.search_videos("cat")] == [3]


def test_a_refused_key_makes_pexels_unavailable_without_the_key_in_it() -> None:
    pexels, _ = client(httpx2.Response(401, json={"error": "bad key"}))
    with pytest.raises(PexelsUnavailableError) as raised:
        pexels.search_videos("cat")
    assert KEY not in str(raised.value)


def test_a_rate_limit_is_waited_out_and_tried_again() -> None:
    pexels, seen = client(httpx2.Response(429), httpx2.Response(200, json={"videos": [video()]}))
    assert len(pexels.search_videos("cat")) == 1
    assert len(seen) == 2


def test_a_download_goes_without_the_key() -> None:
    pexels, seen = client(httpx2.Response(200, content=b"mp4"))
    assert pexels.download_video("https://v/hd.mp4") == b"mp4"
    assert "Authorization" not in seen[0].headers
