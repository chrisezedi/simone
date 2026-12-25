"""Two small log filters that keep one-time codes and key-like addresses out of the logs.

* httpx2 writes an INFO line with the full address of every request. Requests to Google, YouTube
  or Instagram, which is reached through facebook.com, (and the pretend ones used by tests) are
  not logged at all, because their addresses can carry a code, and later upload addresses that
  act like keys. Other services' lines stay.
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
HIDDEN_DOMAINS = (
    "google.com",
    "googleapis.com",
    "youtube.com",
    "facebook.com",
    "trycloudflare.com",  # the temporary video link: its address works like a key
)
ACCESS_LINE_ARGUMENT_COUNT = 5  # client, method, path with query, HTTP version, status
ACCESS_LINE_PATH_POSITION = 2
REQUEST_LINE_ADDRESS_POSITION = 1  # httpx2 logs: 'HTTP Request: %s %s "%s %d %s"'


def _is_hidden_host(host: str) -> bool:
    return any(host == domain or host.endswith(f".{domain}") for domain in HIDDEN_DOMAINS)


class HidePostingRequestLines(logging.Filter):
    """Drops httpx2's request lines to the places Simone posts to: Google, YouTube, Instagram and
    the pretend ones."""

    def __init__(self, pretend_youtube_url: str | None, pretend_instagram_url: str | None) -> None:
        super().__init__()
        self._pretend_hosts_and_ports = frozenset(
            urlsplit(pretend_address).netloc
            for pretend_address in (pretend_youtube_url, pretend_instagram_url)
            if pretend_address is not None
        )

    def filter(self, record: logging.LogRecord) -> bool:
        arguments = record.args
        if not isinstance(arguments, tuple) or len(arguments) <= REQUEST_LINE_ADDRESS_POSITION:
            return True
        address = urlsplit(str(arguments[REQUEST_LINE_ADDRESS_POSITION]))
        if address.netloc in self._pretend_hosts_and_ports:
            return False
        return not _is_hidden_host(address.hostname or "")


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


def install_secret_free_logs(
    pretend_youtube_url: str | None, pretend_instagram_url: str | None = None
) -> Callable[[], None]:
    """Put both filters on their loggers. Call it before the server starts. Gives back a function
    that takes them off again (used by tests)."""
    request_logger = logging.getLogger(REQUEST_LOGGER_NAME)
    access_logger = logging.getLogger(ACCESS_LOGGER_NAME)
    hide_requests = HidePostingRequestLines(pretend_youtube_url, pretend_instagram_url)
    hide_query = HideCallbackQueryString()
    request_logger.addFilter(hide_requests)
    access_logger.addFilter(hide_query)

    def remove_filters() -> None:
        request_logger.removeFilter(hide_requests)
        access_logger.removeFilter(hide_query)

    return remove_filters
