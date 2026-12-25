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


@dataclass
class PretendInstagramState:
    containers: dict[str, PretendContainer] = field(default_factory=dict)
    container_numbers: Iterator[int] = field(default_factory=lambda: count(FIRST_CONTAINER_NUMBER))
    media_numbers: Iterator[int] = field(default_factory=lambda: count(FIRST_MEDIA_NUMBER))
    downloads_left_to_fail: int = 0  # one Post tries a download twice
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


def token_is_accepted(request: Request) -> bool:
    given_scheme, _, token = request.headers.get("authorization", "").partition(" ")
    return given_scheme == "Bearer" and token not in ("", REFUSED_TOKEN)


def refused_token() -> JSONResponse:
    return graph_error(401, "Invalid OAuth access token.", 190)


# --- the steps of a post ---------------------------------------------------------------------


async def read_form(request: Request) -> dict[str, str]:
    values = parse_qs((await request.body()).decode(), keep_blank_values=True)
    return {name: given[0] for name, given in values.items()}


def create_container(instagram: PretendInstagramState, form: dict[str, str]) -> JSONResponse:
    video_link = form.get("video_url")
    if form.get("media_type") != "REELS" or video_link is None:
        return graph_error(400, "Only reels that come by a link are supported here.", 100)
    caption = form.get("caption", "")
    if len(caption) > LONGEST_CAPTION:
        return graph_error(400, "The caption is too long.", 36004, 2207010)
    container_id = str(next(instagram.container_numbers))
    instagram.containers[container_id] = PretendContainer(
        caption=caption, is_ai_generated=form.get("is_ai_generated") == "true"
    )
    download_video(instagram, instagram.containers[container_id], video_link)
    return JSONResponse({"id": container_id})


def download_video(
    instagram: PretendInstagramState, container: PretendContainer, video_link: str
) -> None:
    """The container ends as ERROR when the link gives no video, as on the real Meta."""
    container.status_code = "ERROR"
    if instagram.downloads_left_to_fail > 0:
        instagram.downloads_left_to_fail -= 1
        return
    try:
        with httpx2.stream("GET", video_link) as response:
            container.received_bytes = sum(len(piece) for piece in response.iter_bytes())
    except httpx2.HTTPError:
        return
    if response.status_code == 200:
        container.status_code = "FINISHED"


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
        if "video_status" in asked_fields:
            return graph_error(400, "Invalid parameter", 100, 2207065)
        status_code = container.status_code
        return JSONResponse(
            {
                "status_code": status_code,
                "status": f"Status: {status_code}",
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
        if not token_is_accepted(request):
            return refused_token()
        return JSONResponse({"data": [{"id": PRETEND_ACCOUNT_ID, "username": PRETEND_USERNAME}]})

    @app.get("/v27.0/{object_id}")
    async def read_object(request: Request, object_id: str) -> JSONResponse:
        if not token_is_accepted(request):
            return refused_token()
        return describe_object(instagram, object_id, request.query_params.get("fields", ""))


def add_posting_routes(app: FastAPI, instagram: PretendInstagramState) -> None:
    """Create and publish, at the same paths as the real Meta."""

    @app.post("/v27.0/{account_id}/media")
    async def create(request: Request, account_id: str) -> JSONResponse:
        if not token_is_accepted(request):
            return refused_token()
        if account_id != PRETEND_ACCOUNT_ID:
            return unknown_object(account_id)
        return await run_in_threadpool(create_container, instagram, await read_form(request))

    @app.post("/v27.0/{account_id}/media_publish")
    async def publish(request: Request, account_id: str) -> JSONResponse:
        if not token_is_accepted(request):
            return refused_token()
        if account_id != PRETEND_ACCOUNT_ID:
            return unknown_object(account_id)
        return publish_container(instagram, (await read_form(request)).get("creation_id", ""))


def add_routes_for_testers(app: FastAPI, instagram: PretendInstagramState) -> None:
    """Not on the real Instagram: make things go wrong, and see what was posted."""

    @app.post("/pretend/next-download-fails")
    async def make_next_download_fail() -> JSONResponse:
        """Simone tries again by itself with a new link."""
        instagram.downloads_left_to_fail = 1
        return JSONResponse({"downloads_left_to_fail": instagram.downloads_left_to_fail})

    @app.post("/pretend/next-two-downloads-fail")
    async def make_next_two_downloads_fail() -> JSONResponse:
        """Makes one whole Post fail, because Simone tries a download twice."""
        instagram.downloads_left_to_fail = 2
        return JSONResponse({"downloads_left_to_fail": instagram.downloads_left_to_fail})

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
