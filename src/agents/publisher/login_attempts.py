"""Logins in progress, kept in memory and safe to use from several threads.

An attempt is started when the owner presses Connect, taken once when Google sends the browser
back, and lives at most ten minutes. While its code is being exchanged with Google the attempt
stays "in progress", so ``forget_everything`` (Disconnect) can still cancel it: the caller saves
its result only through ``save_login_if_still_wanted``.
"""

import base64
import hashlib
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum

from agents.publisher.google_login import FinishedLogin
from agents.publisher.youtube_channel import YouTubeChannel

LIFETIME_SECONDS = 600.0
STATE_BYTES = 32
VERIFIER_BYTES = 48


@dataclass(frozen=True)
class StartedLoginAttempt:
    """What the login page address needs. State and verifier never show when printed."""

    state: str = field(repr=False)
    code_verifier: str = field(repr=False)
    code_challenge: str


@dataclass(frozen=True)
class LoginAttempt:
    """An attempt taken at the return from Google, with what the code exchange needs."""

    state: str = field(repr=False)
    code_verifier: str = field(repr=False)
    return_address: str
    board_address: str
    # The brief whose Publish started the login, so the way back reopens that video; None when
    # the login started on the Connected accounts page.
    brief_id: str | None = None


class LoginOutcome(StrEnum):
    """What became of a finished login: kept as the saved one, kept waiting for Switch, or
    dropped because its attempt was forgotten meanwhile."""

    SAVED = "saved"
    WAITING_FOR_SWITCH = "waiting_for_switch"
    FORGOTTEN = "forgotten"


@dataclass(frozen=True)
class WaitingLogin:
    """A finished login to a different channel, waiting for the owner to press Switch."""

    login: FinishedLogin
    channel: YouTubeChannel


@dataclass(frozen=True)
class _RememberedAttempt:
    attempt: LoginAttempt
    started_at: float


@dataclass(frozen=True)
class _HeldWaitingLogin:
    waiting_login: WaitingLogin
    held_at: float


def _s256_challenge(code_verifier: str) -> str:
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


class LoginAttempts:
    """The attempts waiting for Google, the ones being exchanged, and the one waiting login."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._waiting_for_google: dict[str, _RememberedAttempt] = {}
        self._being_exchanged: set[str] = set()
        self._waiting_login: _HeldWaitingLogin | None = None

    def start(
        self, return_address: str, board_address: str, brief_id: str | None = None
    ) -> StartedLoginAttempt:
        """Begin an attempt: a new state, a PKCE verifier and its S256 challenge. ``brief_id``
        is the video whose Publish started it, when one did."""
        state = secrets.token_urlsafe(STATE_BYTES)
        code_verifier = secrets.token_urlsafe(VERIFIER_BYTES)
        attempt = LoginAttempt(
            state=state,
            code_verifier=code_verifier,
            return_address=return_address,
            board_address=board_address,
            brief_id=brief_id,
        )
        with self._lock:
            self._drop_expired_attempts()
            self._waiting_for_google[state] = _RememberedAttempt(attempt, self._clock())
        return StartedLoginAttempt(
            state=state,
            code_verifier=code_verifier,
            code_challenge=_s256_challenge(code_verifier),
        )

    def take(self, state: str) -> LoginAttempt | None:
        """The attempt for this state, once, and only within ten minutes of starting it."""
        with self._lock:
            self._drop_expired_attempts()
            remembered = self._waiting_for_google.pop(state, None)
            if remembered is None:
                return None
            self._being_exchanged.add(state)
            return remembered.attempt

    def save_login_if_still_wanted(
        self, attempt: LoginAttempt, save_or_wait_for_switch: Callable[[], WaitingLogin | None]
    ) -> LoginOutcome:
        """Run the decision and the save as one step under the lock, unless the attempt was
        forgotten (Disconnect) or already used. ``save_or_wait_for_switch`` reads what is saved,
        then either saves the login and returns None (SAVED, and any waiting login is dropped
        because this login answers that question) or returns the login to keep waiting for
        Switch (WAITING_FOR_SWITCH, replacing any older one). If it raises, nothing changes
        here. Never talk to Google inside it: the lock is held."""
        with self._lock:
            if attempt.state not in self._being_exchanged:
                return LoginOutcome.FORGOTTEN
            self._being_exchanged.discard(attempt.state)
            waiting_login = save_or_wait_for_switch()
            if waiting_login is None:
                self._waiting_login = None
                return LoginOutcome.SAVED
            self._waiting_login = _HeldWaitingLogin(waiting_login, self._clock())
            return LoginOutcome.WAITING_FOR_SWITCH

    def end_attempt(self, attempt: LoginAttempt) -> None:
        """End an attempt, whatever its result. Does nothing if it already ended."""
        with self._lock:
            self._being_exchanged.discard(attempt.state)

    def peek_waiting_login(self) -> WaitingLogin | None:
        """The waiting login without using it up, and only within ten minutes of being held."""
        with self._lock:
            return self._unexpired_waiting_login()

    def save_waiting_login_for_switch(self, save: Callable[[WaitingLogin], None]) -> bool:
        """Press Switch: save the waiting login under the lock, and forget it only when the save
        worked, so a failed save loses nothing. False when no login is waiting or its ten
        minutes have passed. Never talk to Google inside ``save``: the lock is held."""
        with self._lock:
            waiting_login = self._unexpired_waiting_login()
            if waiting_login is None:
                return False
            save(waiting_login)
            self._waiting_login = None
            return True

    def forget_everything(self) -> None:
        """Forget every attempt, including those being exchanged, and the waiting login. Waits
        for a save in progress, so a Disconnect pressed during a save ends after it."""
        with self._lock:
            self._waiting_for_google.clear()
            self._being_exchanged.clear()
            self._waiting_login = None

    def _unexpired_waiting_login(self) -> WaitingLogin | None:
        """The waiting login, deleting it when its ten minutes have passed. The caller holds
        the lock."""
        held = self._waiting_login
        if held is None:
            return None
        if self._clock() - held.held_at >= LIFETIME_SECONDS:
            self._waiting_login = None
            return None
        return held.waiting_login

    def _drop_expired_attempts(self) -> None:
        """Forget attempts older than ten minutes. The caller holds the lock."""
        now = self._clock()
        self._waiting_for_google = {
            state: remembered
            for state, remembered in self._waiting_for_google.items()
            if now - remembered.started_at < LIFETIME_SECONDS
        }
