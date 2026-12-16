"""Where Simone talks to Google: the real addresses, or the pretend ones used by tests.

``choose_google_addresses`` is the only way to get addresses, so every caller passes the same
safety check: a test database may never be paired with the real Google.
"""

from dataclasses import dataclass
from urllib.parse import urlparse

from core.config import Settings

TEST_DATABASE_NAME = "simone_test"


class TestDatabaseNeedsPretendGoogleError(Exception):
    """The test database is in use but no pretend Google address is set, so the only choice
    left would be the real Google. Carries no address or password."""

    # The name starts with "Test", so tell pytest this is an error, not a test class to collect.
    __test__ = False

    def __init__(self) -> None:
        super().__init__(
            "The database is simone_test but SIMONE_PRETEND_YOUTUBE_URL is not set; "
            "a test server must never reach the real Google."
        )


@dataclass(frozen=True)
class GoogleAddresses:
    """The three addresses the login needs: Google's login page, the token address and the
    YouTube API base (no trailing slash)."""

    login_page: str
    token: str
    youtube_api: str
    video_upload: str


REAL_GOOGLE_ADDRESSES = GoogleAddresses(
    login_page="https://accounts.google.com/o/oauth2/v2/auth",
    token="https://oauth2.googleapis.com/token",
    youtube_api="https://www.googleapis.com/youtube/v3",
    video_upload="https://www.googleapis.com/upload/youtube/v3/videos",
)


def _database_name(database_url: str) -> str:
    """The database name at the end of a database address, without any password."""
    return urlparse(database_url).path.removeprefix("/")


def choose_google_addresses(settings: Settings) -> GoogleAddresses:
    """The pretend Google's addresses when ``settings.pretend_youtube_url`` is set, else the
    real ones. Refuses the real ones while the database is ``simone_test``."""
    pretend_address = settings.pretend_youtube_url
    if pretend_address is not None:
        return GoogleAddresses(
            login_page=f"{pretend_address}/o/oauth2/v2/auth",
            token=f"{pretend_address}/token",
            youtube_api=f"{pretend_address}/youtube/v3",
            video_upload=f"{pretend_address}/upload/youtube/v3/videos",
        )
    if _database_name(settings.database_url) == TEST_DATABASE_NAME:
        raise TestDatabaseNeedsPretendGoogleError
    return REAL_GOOGLE_ADDRESSES
