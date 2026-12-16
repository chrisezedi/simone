"""The ways a call to Google can fail, named. A failure is only a name: it never carries text
from Google, because that text could echo a code or a key."""

import logging
from enum import StrEnum

logger = logging.getLogger(__name__)


class GoogleFailure(StrEnum):
    PERMISSION_MISSING = "permission_missing"
    NO_LONG_LIVED_LOGIN = "no_long_lived_login"
    KEYS_REFUSED = "keys_refused"
    GOOGLE_UNREACHABLE = "google_unreachable"
    GOOGLE_REFUSED = "google_refused"


def log_google_failure(step_name: str, status_code: int | None, failure: GoogleFailure) -> None:
    """Leave one line saying which login step failed, with what HTTP status (``no_reply`` when
    Google sent none) and which failure. Never Google's text, an address or a key."""
    logger.warning(
        "Google login step %s failed: status=%s failure=%s",
        step_name,
        "no_reply" if status_code is None else status_code,
        failure.value,
    )
