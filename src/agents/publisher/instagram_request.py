"""One safe way to ask Meta's Graph API something about Instagram: the token only in a header,
redirects off, failures logged without the token, the address or Meta's own words.
"""

import logging
from collections.abc import Mapping

import httpx2
from pydantic import BaseModel, ConfigDict, ValidationError

logger = logging.getLogger(__name__)

TOKEN_REFUSED_CODE = 190


class InstagramError(BaseModel):
    """What Meta says when it refuses something. Any part can be missing."""

    model_config = ConfigDict(extra="ignore")

    message: str | None = None
    code: int | None = None
    error_subcode: int | None = None


class _ErrorReply(BaseModel):
    model_config = ConfigDict(extra="ignore")

    error: InstagramError | None = None


def ask_instagram(
    step_name: str,
    method: str,
    address: str,
    *,
    access_token: str,
    http_client: httpx2.Client,
    timeout: httpx2.Timeout,
    form: Mapping[str, str] | None = None,
    query: Mapping[str, str] | None = None,
) -> httpx2.Response | None:
    """Send one request. Gives the answer whatever its status, or None when none came back."""
    try:
        response = http_client.request(
            method,
            address,
            data=form,
            params=query,
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=timeout,
            follow_redirects=False,
        )
    except httpx2.TransportError:  # timeouts are a kind of TransportError
        logger.warning("Instagram: %s got no answer", step_name)
        return None
    if response.status_code != 200:
        error = read_instagram_error(response) or InstagramError()
        logger.warning(
            "Instagram: %s failed, status=%s code=%s subcode=%s",
            step_name,
            response.status_code,
            error.code,
            error.error_subcode,
        )
    return response


def read_instagram_error(response: httpx2.Response) -> InstagramError | None:
    """The error inside an answer, or None when the answer holds none that can be read."""
    try:
        return _ErrorReply.model_validate_json(response.content).error
    except ValidationError:
        return None


def is_clear_refusal(response: httpx2.Response) -> bool:
    """Only a 4xx with a readable error is Instagram clearly saying no. After anything else,
    what happened isn't known."""
    return 400 <= response.status_code < 500 and read_instagram_error(response) is not None


def is_token_refused(response: httpx2.Response) -> bool:
    error = read_instagram_error(response)
    return response.status_code == 401 or (error is not None and error.code == TOKEN_REFUSED_CODE)
