"""``make_video``: asks the running server for a brief's video and prints its progress. No
network: an httpx2 MockTransport plays the server."""

from collections.abc import Callable

import httpx2

from simone.video.make_video_command import (
    EXIT_FAILED,
    EXIT_MADE,
    EXIT_REFUSED,
    main,
)

BRIEF_ID = "b_01PISTONS"


def video(status: str, **fields: object) -> dict[str, object]:
    return {
        "status": status,
        "style": "3d",
        "step": None,
        "chapters_done": None,
        "chapter_count": None,
        "failed_step": None,
        "reason": None,
        "video_path": None,
        "file_present": False,
        **fields,
    }


def step(number: int, label: str) -> dict[str, object]:
    return {"number": number, "total": 8, "label": label}


class Server:
    """Answers the POST with ``post_answer`` and each GET with the next of ``videos``."""

    def __init__(
        self, videos: list[dict[str, object]], post_answer: httpx2.Response | None = None
    ) -> None:
        self.videos = videos
        self.post_answer = post_answer or httpx2.Response(
            202, json={"id": BRIEF_ID, "video_status": "waiting"}
        )
        self.posts = 0

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        if request.method == "POST":
            assert request.url.path == f"/briefs/{BRIEF_ID}/video"
            self.posts += 1
            return self.post_answer
        assert request.url.path == f"/briefs/{BRIEF_ID}"
        current = self.videos.pop(0) if len(self.videos) > 1 else self.videos[0]
        return httpx2.Response(200, json={"id": BRIEF_ID, "topic": "Pistons", "video": current})


def run(server: Server | Callable[[httpx2.Request], httpx2.Response]) -> tuple[int, list[str]]:
    printed: list[str] = []
    handler = server.handler if isinstance(server, Server) else server
    code = main(
        [BRIEF_ID],
        http=httpx2.Client(transport=httpx2.MockTransport(handler)),
        print_line=printed.append,
        sleep=lambda seconds: None,
        environ={},
    )
    return code, printed


def test_it_prints_each_step_once_and_where_the_video_was_saved() -> None:
    server = Server(
        [
            video("waiting"),
            video("making", step=step(1, "Voicing")),
            video("making", step=step(1, "Voicing")),
            video("making", step=step(5, "Writing chapter 1 of 6")),
            video("making", step=step(5, "Writing chapter 2 of 6")),
            video("ready", video_path="/Downloads/Simone Videos/pistons.mp4", file_present=True),
        ]
    )
    code, printed = run(server)
    assert code == EXIT_MADE
    assert printed == [
        f"Asked Simone's server to make the video of brief {BRIEF_ID}.",
        "Waiting for another video to finish…",
        "Step 1 of 8: Voicing",
        "Step 5 of 8: Writing chapter 1 of 6",
        "Step 5 of 8: Writing chapter 2 of 6",
        "Done: /Downloads/Simone Videos/pistons.mp4",
    ]


def test_a_failed_video_says_where_and_why() -> None:
    server = Server(
        [
            video("making", step=step(6, "Checking")),
            video(
                "failed",
                failed_step="checking",
                reason="Chapter 2 still looks broken after 2 fixes: it crashed",
            ),
        ]
    )
    code, printed = run(server)
    assert code == EXIT_FAILED
    assert printed[-2:] == [
        "Couldn't make the video at step 5 of 7 (Checking): "
        "Chapter 2 still looks broken after 2 fixes: it crashed",
        "Run the same command again (or Retry on the board) to continue; it allows $4 more.",
    ]


def test_a_refusal_is_printed_as_the_server_says_it() -> None:
    server = Server(
        [video("ready")],
        post_answer=httpx2.Response(409, json={"error": "This brief already has a video"}),
    )
    code, printed = run(server)
    assert code == EXIT_REFUSED
    assert printed == ["Couldn't start: This brief already has a video"]


def test_a_server_that_isnt_running_is_named() -> None:
    def down(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused")

    code, printed = run(down)
    assert code == EXIT_REFUSED
    assert printed == [
        "Couldn't reach Simone's server at http://127.0.0.1:8000. Start it first: uv run simone"
    ]


def test_the_port_comes_from_simone_port() -> None:
    seen: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(str(request.url))
        return httpx2.Response(404, json={"error": "not found"})

    main(
        [BRIEF_ID],
        http=httpx2.Client(transport=httpx2.MockTransport(handler)),
        print_line=lambda line: None,
        sleep=lambda seconds: None,
        environ={"SIMONE_PORT": "8123"},
    )
    assert seen == [f"http://127.0.0.1:8123/briefs/{BRIEF_ID}/video"]


def test_no_brief_id_is_refused() -> None:
    printed: list[str] = []
    code = main([], print_line=printed.append, environ={})
    assert code == EXIT_REFUSED
    assert printed == ["Usage: uv run make_video <brief id>"]
