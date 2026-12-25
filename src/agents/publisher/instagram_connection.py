"""Can this server post to Instagram, and as which account? One answer for every page and button.

It puts together the token from ``.env``, the safety check for the test database and the short
memory of Instagram's answer (``instagram_account``). A server that can't talk to Instagram still
starts: asking then gives the problem, and nothing is sent.
"""

import logging
from dataclasses import dataclass, field
from enum import StrEnum

import httpx2

from agents.publisher.instagram_account import (
    AccountLookupProblem,
    InstagramAccount,
    RememberedInstagramAccount,
)
from agents.publisher.instagram_addresses import (
    InstagramAddresses,
    TestDatabaseNeedsPretendInstagramError,
    choose_instagram_addresses,
)
from core.config import Settings

logger = logging.getLogger(__name__)


class WhyInstagramUnavailable(StrEnum):
    """Every reason this server can't post to Instagram, for pages and buttons: a setting that is
    wrong before Instagram is asked, or what asking showed (``AccountLookupProblem``)."""

    TOKEN_MISSING = "token_missing"
    TEST_DATABASE_NEEDS_PRETEND = "test_database_needs_pretend"
    TOKEN_REFUSED = "token_refused"
    NO_ACCOUNT = "no_account"
    UNREACHABLE = "unreachable"


_REASON_FOR_PROBLEM = {
    AccountLookupProblem.TOKEN_REFUSED: WhyInstagramUnavailable.TOKEN_REFUSED,
    AccountLookupProblem.NO_ACCOUNT: WhyInstagramUnavailable.NO_ACCOUNT,
    AccountLookupProblem.UNREACHABLE: WhyInstagramUnavailable.UNREACHABLE,
}

# What the owner reads when Instagram can't be ticked, or when Post is refused because of it.
SENTENCE_FOR_NO_ACCOUNT = {
    WhyInstagramUnavailable.TOKEN_MISSING: (
        "Add INSTAGRAM_ACCESS_TOKEN to .env, then restart Simone."
    ),
    WhyInstagramUnavailable.TEST_DATABASE_NEEDS_PRETEND: (
        "This server uses the test database (simone_test), so it won't talk to the real "
        "Instagram. Set SIMONE_PRETEND_INSTAGRAM_URL to the pretend Instagram."
    ),
    WhyInstagramUnavailable.TOKEN_REFUSED: (
        "Instagram refused the access token. Put a new INSTAGRAM_ACCESS_TOKEN in .env, then "
        "restart Simone."
    ),
    WhyInstagramUnavailable.NO_ACCOUNT: (
        "The access token doesn't give Simone any Instagram account. Put a token made for your "
        "account in INSTAGRAM_ACCESS_TOKEN in .env, then restart Simone."
    ),
    WhyInstagramUnavailable.UNREACHABLE: (
        "Couldn't reach Instagram. Check your internet and try again."
    ),
}


@dataclass(frozen=True)
class InstagramAccess:
    """What a request to Instagram needs. The token never shows when printed."""

    addresses: InstagramAddresses
    access_token: str = field(repr=False)


class InstagramConnection:
    """One per server, so every page shares the same memory of Instagram's answer."""

    def __init__(self, settings: Settings, http_client: httpx2.Client) -> None:
        self.access = _access_or_reason(settings)
        self._remembered_account = (
            None
            if isinstance(self.access, WhyInstagramUnavailable)
            else RememberedInstagramAccount(
                self.access.addresses,
                access_token=self.access.access_token,
                http_client=http_client,
            )
        )

    def read(self) -> InstagramAccount | WhyInstagramUnavailable:
        """The account for showing on a page: remembered for a while."""
        return self._ask(fresh=False)

    def read_fresh(self) -> InstagramAccount | WhyInstagramUnavailable:
        """The account right now: for the last check before posting."""
        return self._ask(fresh=True)

    def _ask(self, *, fresh: bool) -> InstagramAccount | WhyInstagramUnavailable:
        if isinstance(self.access, WhyInstagramUnavailable):
            return self.access
        if self._remembered_account is None:  # only narrows the type: there is one with an access
            return WhyInstagramUnavailable.TOKEN_MISSING
        try:
            account = (
                self._remembered_account.read_fresh() if fresh else self._remembered_account.read()
            )
        except Exception as error:
            # Only the kind of error is logged: its text could hold the token.
            logger.error("asking for the Instagram account failed (%s)", type(error).__name__)
            return WhyInstagramUnavailable.UNREACHABLE
        if isinstance(account, AccountLookupProblem):
            return _REASON_FOR_PROBLEM[account]
        return account


def _access_or_reason(settings: Settings) -> InstagramAccess | WhyInstagramUnavailable:
    if settings.instagram_access_token is None:
        return WhyInstagramUnavailable.TOKEN_MISSING
    try:
        addresses = choose_instagram_addresses(settings)
    except TestDatabaseNeedsPretendInstagramError:
        return WhyInstagramUnavailable.TEST_DATABASE_NEEDS_PRETEND
    return InstagramAccess(addresses, settings.instagram_access_token)
