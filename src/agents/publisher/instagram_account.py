"""Which Instagram account the token posts to, and a short memory of the answer so the board can
ask often without asking Instagram each time."""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

import httpx2
from pydantic import BaseModel, ConfigDict, ValidationError

from agents.publisher.instagram_addresses import InstagramAddresses
from agents.publisher.instagram_request import ask_instagram, is_token_refused

ACCOUNT_TIMEOUT = httpx2.Timeout(4.0)
SECONDS_TO_REMEMBER_A_SETTLED_ANSWER = 5 * 60.0
# For problems that can go away by themselves or be fixed on Instagram's side at any moment.
SECONDS_TO_REMEMBER_A_PASSING_PROBLEM = 30.0


@dataclass(frozen=True)
class InstagramAccount:
    """The account a token posts to. ``username`` has no ``@``."""

    account_id: str
    username: str


class AccountLookupProblem(StrEnum):
    """What went wrong when Simone asked Instagram for the token's account. Only what Instagram's
    answer can show; ``WhyInstagramUnavailable`` has every reason, also those found
    without asking."""

    TOKEN_REFUSED = "token_refused"
    UNREACHABLE = "unreachable"  # no answer, or one Simone can't use
    NO_ACCOUNT = "no_account"


class _AccountItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str | None = None
    username: str | None = None


class _AccountListReply(BaseModel):
    model_config = ConfigDict(extra="ignore")

    data: list[_AccountItem] | None = None


def read_instagram_account(
    addresses: InstagramAddresses,
    *,
    access_token: str,
    http_client: httpx2.Client,
) -> InstagramAccount | AccountLookupProblem:
    """The first account the token was given, or what is wrong."""
    response = ask_instagram(
        "account lookup",
        "GET",
        f"{addresses.graph}/me/assigned_instagram_accounts",
        query={"fields": "id,username"},
        access_token=access_token,
        http_client=http_client,
        timeout=ACCOUNT_TIMEOUT,
    )
    if response is None:
        return AccountLookupProblem.UNREACHABLE
    if is_token_refused(response):
        return AccountLookupProblem.TOKEN_REFUSED
    if response.status_code != 200:
        return AccountLookupProblem.UNREACHABLE
    return _account_from_answer(response)


def _account_from_answer(response: httpx2.Response) -> InstagramAccount | AccountLookupProblem:
    try:
        accounts = _AccountListReply.model_validate_json(response.content).data
    except ValidationError:
        return AccountLookupProblem.UNREACHABLE
    if accounts is None:
        return AccountLookupProblem.UNREACHABLE
    if not accounts:
        return AccountLookupProblem.NO_ACCOUNT
    first = accounts[0]
    if not first.id or not first.username:
        return AccountLookupProblem.UNREACHABLE
    return InstagramAccount(account_id=first.id, username=first.username)


@dataclass(frozen=True)
class _RememberedAnswer:
    answer: InstagramAccount | AccountLookupProblem
    forget_at: float


def _seconds_to_remember(answer: InstagramAccount | AccountLookupProblem) -> float:
    if isinstance(answer, InstagramAccount) or answer is AccountLookupProblem.TOKEN_REFUSED:
        return SECONDS_TO_REMEMBER_A_SETTLED_ANSWER
    return SECONDS_TO_REMEMBER_A_PASSING_PROBLEM


class RememberedInstagramAccount:
    """The token's account, asked for at most once in a while. Safe to share between threads:
    while one asks Instagram, the others wait for its answer."""

    def __init__(
        self,
        addresses: InstagramAddresses,
        *,
        access_token: str,
        http_client: httpx2.Client,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._addresses = addresses
        self._access_token = access_token
        self._http_client = http_client
        self._clock = clock
        self._lock = threading.Lock()
        self._remembered: _RememberedAnswer | None = None

    def read(self) -> InstagramAccount | AccountLookupProblem:
        """The remembered answer while it is recent enough, else a new one."""
        with self._lock:
            remembered = self._remembered
            if remembered is not None and self._clock() < remembered.forget_at:
                return remembered.answer
            return self._ask_and_remember()

    def read_fresh(self) -> InstagramAccount | AccountLookupProblem:
        """Always asks Instagram, and remembers the new answer."""
        with self._lock:
            return self._ask_and_remember()

    def _ask_and_remember(self) -> InstagramAccount | AccountLookupProblem:
        """Only call it while holding the lock."""
        answer = read_instagram_account(
            self._addresses, access_token=self._access_token, http_client=self._http_client
        )
        self._remembered = _RememberedAnswer(answer, self._clock() + _seconds_to_remember(answer))
        return answer
