"""The two log filters that keep codes, keys and Google addresses out of the logs."""

import logging
from collections.abc import Iterator

import httpx2
import pytest
from uvicorn.logging import AccessFormatter

from core.api.secret_free_logs import install_secret_free_logs

PRETEND_ADDRESS = "http://127.0.0.1:8002"
PRETEND_INSTAGRAM_ADDRESS = "http://127.0.0.1:8003"
CALLBACK_PATH = "/connected-accounts/youtube/callback"


@pytest.fixture
def installed(caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    caplog.set_level(logging.INFO)
    remove_filters = install_secret_free_logs(PRETEND_ADDRESS)
    yield
    remove_filters()


def messages_from(caplog: pytest.LogCaptureFixture, logger_name: str) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.name == logger_name]


def request_through_httpx2(address: str) -> None:
    client = httpx2.Client(transport=httpx2.MockTransport(lambda request: httpx2.Response(200)))
    client.get(address)


@pytest.mark.parametrize(
    "address",
    [
        "https://accounts.google.com/o/oauth2/v2/auth?state=abc",
        "https://oauth2.googleapis.com/token",
        "https://www.googleapis.com/youtube/v3/channels?part=snippet&mine=true",
        "https://www.googleapis.com/upload/youtube/v3/videos?upload_id=KEY",
        "https://upload.youtube.com/anything",
        f"{PRETEND_ADDRESS}/token",
        f"{PRETEND_ADDRESS}/youtube/v3/channels?mine=true",
    ],
)
def test_a_request_line_for_google_or_youtube_is_not_logged(
    address: str, caplog: pytest.LogCaptureFixture, installed: None
) -> None:
    request_through_httpx2(address)
    assert messages_from(caplog, "httpx2") == []


@pytest.mark.parametrize(
    "address",
    [
        "https://openrouter.ai/api/v1/chat",
        "https://api.exa.ai/search",
        "https://notgoogleapis.com/x",
        "https://google.com.example.org/x",
        "http://127.0.0.1:8003/x",
    ],
)
def test_request_lines_for_other_services_stay(
    address: str, caplog: pytest.LogCaptureFixture, installed: None
) -> None:
    request_through_httpx2(address)
    [message] = messages_from(caplog, "httpx2")
    assert address in message


def uvicorn_access_record(full_path: str) -> logging.LogRecord:
    """A record built the way uvicorn builds its access line."""
    return logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg='%s - "%s %s HTTP/%s" %d',
        args=("127.0.0.1:5000", "GET", full_path, "1.1", 303),
        exc_info=None,
    )


def access_line_for(full_path: str, installed: None) -> str:
    del installed
    record = uvicorn_access_record(full_path)
    logger = logging.getLogger("uvicorn.access")
    assert logger.filter(record)
    return AccessFormatter(fmt="%(request_line)s", use_colors=False).format(record)


def test_the_callback_access_line_keeps_its_path_and_loses_the_query(installed: None) -> None:
    line = access_line_for(f"{CALLBACK_PATH}?code=4%2FSECRET&state=STATE&scope=x", installed)
    assert line == f"GET {CALLBACK_PATH} HTTP/1.1"


def test_other_access_lines_are_left_as_they_are(installed: None) -> None:
    assert access_line_for("/briefs?limit=5", installed) == "GET /briefs?limit=5 HTTP/1.1"
    assert access_line_for(CALLBACK_PATH, installed) == f"GET {CALLBACK_PATH} HTTP/1.1"
    assert access_line_for("/connected-accounts", installed) == "GET /connected-accounts HTTP/1.1"


def test_the_filters_leave_after_the_returned_remover_is_called(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    install_secret_free_logs(PRETEND_ADDRESS)()
    request_through_httpx2("https://oauth2.googleapis.com/token")
    assert len(messages_from(caplog, "httpx2")) == 1


def test_without_a_pretend_address_only_the_real_google_is_hidden(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    remove_filters = install_secret_free_logs(None)
    try:
        request_through_httpx2("https://oauth2.googleapis.com/token")
        request_through_httpx2(f"{PRETEND_ADDRESS}/token")
    finally:
        remove_filters()
    assert len(messages_from(caplog, "httpx2")) == 1


@pytest.fixture
def installed_with_pretend_instagram(caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    caplog.set_level(logging.INFO)
    remove_filters = install_secret_free_logs(PRETEND_ADDRESS, PRETEND_INSTAGRAM_ADDRESS)
    yield
    remove_filters()


@pytest.mark.parametrize(
    "address",
    [
        "https://graph.facebook.com/v27.0/me/assigned_instagram_accounts?fields=id",
        "https://rupload.facebook.com/ig-api-upload/v27.0/123?key=KEY",
        "https://made-up-words.trycloudflare.com/secret-path.mp4",
        f"{PRETEND_INSTAGRAM_ADDRESS}/v27.0/123",
        f"{PRETEND_ADDRESS}/token",
    ],
)
def test_a_request_line_for_instagram_is_not_logged(
    address: str, caplog: pytest.LogCaptureFixture, installed_with_pretend_instagram: None
) -> None:
    request_through_httpx2(address)
    assert messages_from(caplog, "httpx2") == []


@pytest.mark.parametrize(
    "address", ["https://notfacebook.com/x", "https://facebook.com.example.org/x"]
)
def test_request_lines_for_lookalikes_of_facebook_stay(
    address: str, caplog: pytest.LogCaptureFixture, installed_with_pretend_instagram: None
) -> None:
    request_through_httpx2(address)
    assert len(messages_from(caplog, "httpx2")) == 1
