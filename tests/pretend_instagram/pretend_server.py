"""The pretend Instagram. Simone swaps Meta's hosts for this server's address and keeps the paths,
so a post can be tried from start to end without touching a real account.

The answers copy what the real Meta gave on 2026-12-25. Any token works except ``refused-token``.
All state lives inside the app that ``create_pretend_instagram`` returns, so every test gets a
fresh pretend Instagram."""

from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import count
from typing import Literal
from urllib.parse import parse_qs

import httpx2
from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

PRETEND_ACCOUNT_ID = "17841400000000001"
PRETEND_USERNAME = "example_account"
REFUSED_TOKEN = "refused-token"
LONGEST_CAPTION = 2200
FIRST_CONTAINER_NUMBER = 18000000000000001
FIRST_MEDIA_NUMBER = 17900000000000001


@dataclass
class PretendContainer:
    """One reel: first created, then given its file, then perhaps published."""

    caption: str
    is_ai_generated: bool
    received_bytes: int = 0
    status_code: Literal["IN_PROGRESS", "FINISHED", "ERROR", "PUBLISHED"] = "IN_PROGRESS"
    media_id: str | None = None
    upload_failed: bool = False
    came_by_link: bool = False


@dataclass
class PretendInstagramState:
    containers: dict[str, PretendContainer] = field(default_factory=dict)
    container_numbers: Iterator[int] = field(default_factory=lambda: count(FIRST_CONTAINER_NUMBER))
    media_numbers: Iterator[int] = field(default_factory=lambda: count(FIRST_MEDIA_NUMBER))
    next_upload: Literal[
        "works", "fails", "answers_failed_but_finishes", "answers_failed_and_never_finishes"
    ] = "works"
    # One Post sends a lost file three times. Until then a link doesn't help either.
    uploads_left_to_fail: int = 0
    next_link_fails: bool = False
    next_publish: Literal[
        "works", "answer_is_lost", "answers_unknown_error", "hits_the_daily_limit"
    ] = "works"


# --- Meta's refusals -------------------------------------------------------------------------


def graph_error(
    status_code: int, message: str, code: int, subcode: int | None = None
) -> JSONResponse:
    error: dict[str, str | int] = {"message": message, "type": "OAuthException", "code": code}
    if subcode is not None:
        error["error_subcode"] = subcode
    return JSONResponse({"error": error}, status_code=status_code)


def unknown_object(object_id: str) -> JSONResponse:
    return graph_error(400, f"Object with ID '{object_id}' does not exist", 100, 33)


def upload_error(status_code: int, error_type: str, message: str) -> JSONResponse:
    details = {"retriable": False, "type": error_type, "message": message}
    return JSONResponse({"debug_info": details}, status_code=status_code)


def token_is_accepted(request: Request, scheme: Literal["Bearer", "OAuth"]) -> bool:
    given_scheme, _, token = request.headers.get("authorization", "").partition(" ")
    return given_scheme == scheme and token not in ("", REFUSED_TOKEN)


def refused_token() -> JSONResponse:
    return graph_error(401, "Invalid OAuth access token.", 190)


# --- the steps of a post ---------------------------------------------------------------------


async def read_form(request: Request) -> dict[str, str]:
    values = parse_qs((await request.body()).decode(), keep_blank_values=True)
    return {name: given[0] for name, given in values.items()}


async def count_received_bytes(request: Request) -> int:
    """Counts the file piece by piece, so a big video is never held in memory."""
    received_bytes = 0
    async for piece in request.stream():
        received_bytes += len(piece)
    return received_bytes


def create_container(
    instagram: PretendInstagramState, form: dict[str, str], server_address: str
) -> JSONResponse:
    video_link = form.get("video_url")
    is_reel = form.get("media_type") == "REELS"
    if not is_reel or (video_link is None and form.get("upload_type") != "resumable"):
        return graph_error(400, "Only reels sent as a file or a link are supported here.", 100)
    caption = form.get("caption", "")
    if len(caption) > LONGEST_CAPTION:
        return graph_error(400, "The caption is too long.", 36004, 2207010)
    container_id = str(next(instagram.container_numbers))
    instagram.containers[container_id] = PretendContainer(
        caption=caption, is_ai_generated=form.get("is_ai_generated") == "true"
    )
    if video_link is not None:
        download_video(instagram, instagram.containers[container_id], video_link)
        return JSONResponse({"id": container_id})
    address = f"{server_address}ig-api-upload/v27.0/{container_id}"
    return JSONResponse({"id": container_id, "uri": address})


def download_video(
    instagram: PretendInstagramState, container: PretendContainer, video_link: str
) -> None:
    """The container ends as ERROR when the link gives no video, as on the real Meta."""
    container.came_by_link = True
    this_link_fails, instagram.next_link_fails = instagram.next_link_fails, False
    container.status_code = "ERROR"
    if this_link_fails or instagram.uploads_left_to_fail > 0:
        return
    try:
        with httpx2.stream("GET", video_link) as response:
            container.received_bytes = sum(len(piece) for piece in response.iter_bytes())
    except httpx2.HTTPError:
        return
    if response.status_code == 200:
        container.status_code = "FINISHED"


def receive_file(
    instagram: PretendInstagramState,
    container_id: str,
    received_bytes: int,
    offset_and_file_size: tuple[str | None, str | None],
) -> JSONResponse:
    """The real Meta can lose the file and still call the container finished, so the answer and
    the status the container ends in are chosen apart."""
    container = instagram.containers.get(container_id)
    if container is None:
        return upload_error(400, "NotFoundError", "No such upload")
    if offset_and_file_size != ("0", str(received_bytes)):
        return upload_error(400, "OffsetInvalidError", "The offset or file size is wrong")
    this_upload, instagram.next_upload = instagram.next_upload, "works"
    if instagram.uploads_left_to_fail > 0:
        this_upload = "fails"
        instagram.uploads_left_to_fail -= 1
    container.received_bytes = received_bytes
    if this_upload == "fails":
        container.status_code = "ERROR"
    elif this_upload != "answers_failed_and_never_finishes":  # else it stays IN_PROGRESS
        container.status_code = "FINISHED"
    if this_upload != "works":
        container.upload_failed = True
        return upload_error(400, "ProcessingFailedError", "Request processing failed")
    return JSONResponse({"success": True, "message": "Upload successful."})


def publish_container(instagram: PretendInstagramState, container_id: str) -> JSONResponse:
    container = instagram.containers.get(container_id)
    if container is None:
        return unknown_object(container_id)
    if container.status_code == "PUBLISHED":
        return graph_error(400, "The media has already been published.", 9007)
    if container.status_code != "FINISHED":
        return graph_error(400, "The media is not ready for publishing.", 9007, 2207027)
    this_publish, instagram.next_publish = instagram.next_publish, "works"
    if this_publish == "hits_the_daily_limit":
        return graph_error(400, "Application request limit reached", 9, 2207042)
    container.status_code = "PUBLISHED"
    container.media_id = str(next(instagram.media_numbers))
    if this_publish == "answer_is_lost":
        return graph_error(500, "An unexpected error has occurred.", 2)
    if this_publish == "answers_unknown_error":
        return graph_error(400, "An unknown error has occurred.", 1)
    return JSONResponse({"id": container.media_id})


def permalink_of(media_id: str) -> str:
    return f"https://www.instagram.com/reel/pretend-{media_id}/"


def describe_object(
    instagram: PretendInstagramState, object_id: str, asked_fields: str
) -> JSONResponse:
    """A container's status or a published reel's link, by its id."""
    container = instagram.containers.get(object_id)
    if container is not None:
        if container.came_by_link and "video_status" in asked_fields:
            return graph_error(400, "Invalid parameter", 100, 2207065)
        status_code = container.status_code
        uploading_phase = {"status": "error" if container.upload_failed else "complete"}
        return JSONResponse(
            {
                "status_code": status_code,
                "status": f"Status: {status_code}",
                "video_status": {"uploading_phase": uploading_phase},
                "id": object_id,
            }
        )
    if any(posted.media_id == object_id for posted in instagram.containers.values()):
        return JSONResponse({"permalink": permalink_of(object_id), "id": object_id})
    return unknown_object(object_id)


def list_published_posts(instagram: PretendInstagramState) -> list[dict[str, str | int | bool]]:
    return [
        {
            "caption": container.caption,
            "is_ai_generated": container.is_ai_generated,
            "received_bytes": container.received_bytes,
            "came_by_link": container.came_by_link,
            "address": permalink_of(container.media_id),
        }
        for container in instagram.containers.values()
        if container.media_id is not None
    ]


# --- the app ---------------------------------------------------------------------------------


def create_pretend_instagram() -> FastAPI:
    """Build a fresh pretend Instagram."""
    instagram = PretendInstagramState()
    app = FastAPI(title="Pretend Instagram", docs_url=None, redoc_url=None)
    add_reading_routes(app, instagram)
    add_posting_routes(app, instagram)
    add_routes_for_testers(app, instagram)
    return app


def add_reading_routes(app: FastAPI, instagram: PretendInstagramState) -> None:
    """The account, a container's status and a reel's link, at the same paths as the real Meta."""

    @app.get("/v27.0/me/assigned_instagram_accounts")
    async def assigned_accounts(request: Request) -> JSONResponse:
        if not token_is_accepted(request, "Bearer"):
            return refused_token()
        return JSONResponse({"data": [{"id": PRETEND_ACCOUNT_ID, "username": PRETEND_USERNAME}]})

    @app.get("/v27.0/{object_id}")
    async def read_object(request: Request, object_id: str) -> JSONResponse:
        if not token_is_accepted(request, "Bearer"):
            return refused_token()
        return describe_object(instagram, object_id, request.query_params.get("fields", ""))


def add_posting_routes(app: FastAPI, instagram: PretendInstagramState) -> None:
    """Create, upload and publish, at the same paths as the real Meta."""

    @app.post("/v27.0/{account_id}/media")
    async def create(request: Request, account_id: str) -> JSONResponse:
        if not token_is_accepted(request, "Bearer"):
            return refused_token()
        if account_id != PRETEND_ACCOUNT_ID:
            return unknown_object(account_id)
        form = await read_form(request)
        return await run_in_threadpool(create_container, instagram, form, str(request.base_url))

    @app.post("/ig-api-upload/v27.0/{container_id}")
    async def upload_file(request: Request, container_id: str) -> JSONResponse:
        received_bytes = await count_received_bytes(request)
        if not token_is_accepted(request, "OAuth"):
            return upload_error(401, "NotAuthorizedError", "The token was refused")
        offset_and_file_size = (request.headers.get("offset"), request.headers.get("file_size"))
        return receive_file(instagram, container_id, received_bytes, offset_and_file_size)

    @app.post("/v27.0/{account_id}/media_publish")
    async def publish(request: Request, account_id: str) -> JSONResponse:
        if not token_is_accepted(request, "Bearer"):
            return refused_token()
        if account_id != PRETEND_ACCOUNT_ID:
            return unknown_object(account_id)
        return publish_container(instagram, (await read_form(request)).get("creation_id", ""))


def add_routes_for_testers(app: FastAPI, instagram: PretendInstagramState) -> None:
    """Not on the real Instagram: make things go wrong, and see what was posted."""

    @app.post("/pretend/next-upload-fails")
    async def make_next_upload_fail() -> JSONResponse:
        instagram.next_upload = "fails"
        return JSONResponse({"next_upload": instagram.next_upload})

    @app.post("/pretend/next-link-fails")
    async def make_next_link_fail() -> JSONResponse:
        """Instagram can't download the full HD video, so Simone sends a smaller copy."""
        instagram.next_link_fails = True
        return JSONResponse({"next_link_fails": instagram.next_link_fails})

    @app.post("/pretend/next-three-uploads-fail")
    async def make_next_three_uploads_fail() -> JSONResponse:
        """Makes one whole Post fail, because Simone sends a lost file three times."""
        instagram.uploads_left_to_fail = 3
        return JSONResponse({"uploads_left_to_fail": instagram.uploads_left_to_fail})

    @app.post("/pretend/next-upload-answers-failed-but-finishes")
    async def make_next_upload_answer_failed_but_finish() -> JSONResponse:
        instagram.next_upload = "answers_failed_but_finishes"
        return JSONResponse({"next_upload": instagram.next_upload})

    @app.post("/pretend/next-upload-answers-failed-and-never-finishes")
    async def make_next_upload_never_finish() -> JSONResponse:
        instagram.next_upload = "answers_failed_and_never_finishes"
        return JSONResponse({"next_upload": instagram.next_upload})

    @app.post("/pretend/next-publish-answer-is-lost")
    async def make_next_publish_answer_get_lost() -> JSONResponse:
        instagram.next_publish = "answer_is_lost"
        return JSONResponse({"next_publish": instagram.next_publish})

    @app.post("/pretend/next-publish-answers-unknown-error")
    async def make_next_publish_answer_unknown_error() -> JSONResponse:
        """The reel goes out, but the answer is Meta's error 1."""
        instagram.next_publish = "answers_unknown_error"
        return JSONResponse({"next_publish": instagram.next_publish})

    @app.post("/pretend/next-publish-hits-the-daily-limit")
    async def make_next_publish_hit_the_daily_limit() -> JSONResponse:
        """A real refusal: the reel stays unpublished."""
        instagram.next_publish = "hits_the_daily_limit"
        return JSONResponse({"next_publish": instagram.next_publish})

    @app.get("/pretend/posts")
    async def posts() -> JSONResponse:
        return JSONResponse(list_published_posts(instagram))
