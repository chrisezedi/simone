"""Which YouTube channel a login belongs to (``channels.list`` with ``mine=true``)."""

from dataclasses import dataclass

import httpx2
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agents.publisher.google_addresses import GoogleAddresses
from agents.publisher.google_failures import GoogleFailure, log_google_failure
from agents.publisher.google_request import send_to_google

CHANNEL_STEP_NAME = "channel_lookup"


@dataclass(frozen=True)
class YouTubeChannel:
    """The channel a login posts to. ``handle`` is like ``@example_channel``, or None."""

    channel_id: str
    title: str
    handle: str | None


@dataclass(frozen=True)
class NoChannel:
    """The Google account has no YouTube channel."""


class _Snippet(BaseModel):
    model_config = ConfigDict(extra="ignore")

    title: str | None = None
    custom_url: str | None = Field(default=None, alias="customUrl")


class _ChannelItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str | None = None
    snippet: _Snippet | None = None


class _ChannelListReply(BaseModel):
    model_config = ConfigDict(extra="ignore")

    items: list[_ChannelItem] | None = None


def _channel_from_item(item: _ChannelItem) -> YouTubeChannel | GoogleFailure:
    if item.id is None or item.snippet is None or item.snippet.title is None:
        return GoogleFailure.GOOGLE_REFUSED
    return YouTubeChannel(
        channel_id=item.id, title=item.snippet.title, handle=item.snippet.custom_url
    )


def read_logged_in_channel(
    addresses: GoogleAddresses,
    *,
    access_token: str,
    http_client: httpx2.Client,
) -> YouTubeChannel | NoChannel | GoogleFailure:
    """The channel the access token belongs to. The token goes in a header, so the request
    address (which httpx2 logs) holds nothing secret."""
    response = send_to_google(
        http_client,
        CHANNEL_STEP_NAME,
        "GET",
        f"{addresses.youtube_api}/channels",
        query={"part": "snippet", "mine": "true"},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    if isinstance(response, GoogleFailure):
        return response
    if response.status_code != 200:
        log_google_failure(CHANNEL_STEP_NAME, response.status_code, GoogleFailure.GOOGLE_REFUSED)
        return GoogleFailure.GOOGLE_REFUSED
    try:
        reply = _ChannelListReply.model_validate_json(response.content)
    except ValidationError:
        log_google_failure(CHANNEL_STEP_NAME, response.status_code, GoogleFailure.GOOGLE_REFUSED)
        return GoogleFailure.GOOGLE_REFUSED
    if not reply.items:
        return NoChannel()
    channel = _channel_from_item(reply.items[0])
    if isinstance(channel, GoogleFailure):
        log_google_failure(CHANNEL_STEP_NAME, response.status_code, channel)
    return channel
