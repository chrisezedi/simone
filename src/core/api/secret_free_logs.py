"""Two small log filters that keep one-time codes and key-like addresses out of the logs.

* httpx2 writes an INFO line with the full address of every request. Requests to Google or
  YouTube (and the pretend Google used by tests) are not logged at all, because their addresses
  can carry a code, and later upload addresses that act like keys. Other services' lines stay.
* uvicorn's access log prints the query string of every request. For Google's return to
  ``/connected-accounts/youtube/callback`` (which carries the code and state) the line keeps the
  path and loses the query. Every other access line stays as it is.
"""

import logging
from collections.abc import Callable
from urllib.parse import urlsplit

from core.api.connected_accounts_routes import GOOGLE_RETURN_PATH

REQUEST_LOGGER_NAME = "httpx2"
ACCESS_LOGGER_NAME = "uvicorn.access"
GOOGLE_AND_YOUTUBE_DOMAINS = ("google.com", "googleapis.com", "youtube.com")
ACCESS_LINE_ARGUMENT_COUNT = 5  # client, method, path with query, HTTP version, status
ACCESS_LINE_PATH_POSITION = 2
REQUEST_LINE_ADDRESS_POSITION = 1  # httpx2 logs: 'HTTP Request: %s %s "%s %d %s"'


def _is_google_or_youtube_host(host: str) -> bool:
    return any(
        host == domain or host.endswith(f".{domain}") for domain in GOOGLE_AND_YOUTUBE_DOMAINS
    )


class HideGoogleRequestLines(logging.Filter):
    """Drops httpx2's request lines whose address is Google, YouTube or the pretend Google."""

    def __init__(self, pretend_youtube_url: str | None) -> None:
        super().__init__()
        self._pretend_host_and_port = (
            None if pretend_youtube_url is None else urlsplit(pretend_youtube_url).netloc
        )

    def filter(self, record: logging.LogRecord) -> bool:
        arguments = record.args
        if not isinstance(arguments, tuple) or len(arguments) <= REQUEST_LINE_ADDRESS_POSITION:
            return True
        address = urlsplit(str(arguments[REQUEST_LINE_ADDRESS_POSITION]))
        if address.netloc == self._pretend_host_and_port:
            return False
        return not _is_google_or_youtube_host(address.hostname or "")


class HideCallbackQueryString(logging.Filter):
    """Cuts the query string off uvicorn's access line for the Google return, and nothing else."""

    def filter(self, record: logging.LogRecord) -> bool:
        arguments = record.args
        if not isinstance(arguments, tuple) or len(arguments) != ACCESS_LINE_ARGUMENT_COUNT:
            return True
        path_with_query = arguments[ACCESS_LINE_PATH_POSITION]
        if isinstance(path_with_query, str) and path_with_query.startswith(
            f"{GOOGLE_RETURN_PATH}?"
        ):
            record.args = (
                *arguments[:ACCESS_LINE_PATH_POSITION],
                GOOGLE_RETURN_PATH,
                *arguments[ACCESS_LINE_PATH_POSITION + 1 :],
            )
        return True


def install_secret_free_logs(pretend_youtube_url: str | None) -> Callable[[], None]:
    """Put both filters on their loggers. Call it before the server starts. Gives back a function
    that takes them off again (used by tests)."""
    request_logger = logging.getLogger(REQUEST_LOGGER_NAME)
    access_logger = logging.getLogger(ACCESS_LOGGER_NAME)
    hide_requests = HideGoogleRequestLines(pretend_youtube_url)
    hide_query = HideCallbackQueryString()
    request_logger.addFilter(hide_requests)
    access_logger.addFilter(hide_query)

    def remove_filters() -> None:
        request_logger.removeFilter(hide_requests)
        access_logger.removeFilter(hide_query)

    return remove_filters
