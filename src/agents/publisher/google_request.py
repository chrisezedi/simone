"""One safe way to call Google: ten second timeout, redirects off, failures named.

httpx2 logs the address of every request at INFO, so callers must only pass addresses that hold
nothing secret; codes and keys go in the body or a header.
"""

from collections.abc import Mapping

import httpx2

from agents.publisher.google_failures import GoogleFailure, log_google_failure

TIMEOUT_SECONDS = 10.0
SERVER_ERROR_FIRST_STATUS = 500


def new_google_http_client() -> httpx2.Client:
    """The client used when the caller does not inject one."""
    return httpx2.Client(timeout=TIMEOUT_SECONDS, follow_redirects=False)


def send_to_google(
    http_client: httpx2.Client,
    step_name: str,
    method: str,
    address: str,
    *,
    form: Mapping[str, str] | None = None,
    query: Mapping[str, str] | None = None,
    headers: Mapping[str, str] | None = None,
) -> httpx2.Response | GoogleFailure:
    """Send one request for the named login step. A timeout, a connection error or a 5xx reply
    gives GOOGLE_UNREACHABLE (and leaves a log line); any other reply, even a redirect (which is
    not followed), is handed back for the caller."""
    try:
        response = http_client.request(
            method,
            address,
            data=form,
            params=query,
            headers=headers,
            timeout=TIMEOUT_SECONDS,
            follow_redirects=False,
        )
    except httpx2.TransportError:  # timeouts are a kind of TransportError
        log_google_failure(step_name, None, GoogleFailure.GOOGLE_UNREACHABLE)
        return GoogleFailure.GOOGLE_UNREACHABLE
    if response.status_code >= SERVER_ERROR_FIRST_STATUS:
        log_google_failure(step_name, response.status_code, GoogleFailure.GOOGLE_UNREACHABLE)
        return GoogleFailure.GOOGLE_UNREACHABLE
    return response
