"""Where Simone talks to Instagram: the real addresses, or the pretend ones used by tests.

``choose_instagram_addresses`` is the only way to get addresses, so every caller passes the same
safety check: a test database may never be paired with the real Instagram.
"""

from dataclasses import dataclass
from urllib.parse import urlparse

from agents.publisher.google_addresses import TEST_DATABASE_NAME
from core.config import Settings

GRAPH_PATH = "/v27.0"
FILE_UPLOAD_PATH = "/ig-api-upload/v27.0"


class TestDatabaseNeedsPretendInstagramError(Exception):
    """The test database is in use but no pretend Instagram address is set, so the only choice
    left would be the real Instagram. Carries no address or password."""

    # The name starts with "Test", so tell pytest this is an error, not a test class to collect.
    __test__ = False

    def __init__(self) -> None:
        super().__init__(
            "The database is simone_test but SIMONE_PRETEND_INSTAGRAM_URL is not set; "
            "a test server must never reach the real Instagram."
        )


@dataclass(frozen=True)
class InstagramAddresses:
    """Meta's Graph API, and the place video files are sent to (no trailing slashes)."""

    graph: str
    file_upload: str


REAL_INSTAGRAM_ADDRESSES = InstagramAddresses(
    graph=f"https://graph.facebook.com{GRAPH_PATH}",
    file_upload=f"https://rupload.facebook.com{FILE_UPLOAD_PATH}",
)


def choose_instagram_addresses(settings: Settings) -> InstagramAddresses:
    """The pretend Instagram's addresses when ``settings.pretend_instagram_url`` is set, else
    the real ones. Refuses the real ones while the database is ``simone_test``."""
    pretend_address = settings.pretend_instagram_url
    if pretend_address is not None:
        return InstagramAddresses(
            graph=f"{pretend_address}{GRAPH_PATH}",
            file_upload=f"{pretend_address}{FILE_UPLOAD_PATH}",
        )
    if urlparse(settings.database_url).path.removeprefix("/") == TEST_DATABASE_NAME:
        raise TestDatabaseNeedsPretendInstagramError
    return REAL_INSTAGRAM_ADDRESSES
