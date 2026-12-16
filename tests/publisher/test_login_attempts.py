"""Login attempts: one-time, ten-minute, in memory."""

import base64
import hashlib
from collections.abc import Callable

import pytest

from agents.publisher.google_login import FinishedLogin
from agents.publisher.login_attempts import LoginAttempt, LoginAttempts, LoginOutcome, WaitingLogin
from agents.publisher.youtube_channel import YouTubeChannel

RETURN_ADDRESS = "http://localhost:8000/connected-accounts/youtube/callback"
BOARD_ADDRESS = "http://localhost:5173"


class FakeClock:
    def __init__(self) -> None:
        self.seconds = 1000.0

    def __call__(self) -> float:
        return self.seconds


def make_waiting_login(token: str = "access-1") -> WaitingLogin:
    return WaitingLogin(
        login=FinishedLogin(access_token=token, refresh_token="refresh-1", expires_at=None),
        channel=YouTubeChannel(channel_id="UC1", title="Other", handle=None),
    )


def save_with(
    attempts: LoginAttempts, attempt: LoginAttempt, action: Callable[[], None]
) -> LoginOutcome:
    """Finish an attempt with a save that does not wait for Switch."""

    def save_and_keep_nothing_waiting() -> None:
        action()
        return None

    return attempts.save_login_if_still_wanted(attempt, save_and_keep_nothing_waiting)


def hold_for_switch(
    attempts: LoginAttempts, attempt: LoginAttempt, waiting_login: WaitingLogin
) -> LoginOutcome:
    """Finish an attempt whose channel differs, so its login waits for Switch."""
    return attempts.save_login_if_still_wanted(attempt, lambda: waiting_login)


def switch_and_read_token(attempts: LoginAttempts) -> str | None:
    """Press Switch with a save that only notes the access token; None when nothing waits."""
    seen: list[str] = []
    switched = attempts.save_waiting_login_for_switch(
        lambda waiting: seen.append(waiting.login.access_token)
    )
    return seen[0] if switched else None


def test_a_started_attempt_has_a_long_random_state_and_a_matching_s256_challenge() -> None:
    attempts = LoginAttempts()
    first = attempts.start(RETURN_ADDRESS, BOARD_ADDRESS)
    second = attempts.start(RETURN_ADDRESS, BOARD_ADDRESS)
    assert len(first.state) >= 40
    assert first.state != second.state
    digest = hashlib.sha256(first.code_verifier.encode("ascii")).digest()
    expected = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    assert first.code_challenge == expected
    assert 43 <= len(first.code_verifier) <= 128


def test_taking_an_attempt_gives_back_what_was_remembered_once() -> None:
    attempts = LoginAttempts()
    started = attempts.start(RETURN_ADDRESS, BOARD_ADDRESS)
    taken = attempts.take(started.state)
    assert taken is not None
    assert taken.code_verifier == started.code_verifier
    assert taken.return_address == RETURN_ADDRESS
    assert taken.board_address == BOARD_ADDRESS
    assert attempts.take(started.state) is None


def test_an_unknown_state_gives_nothing() -> None:
    assert LoginAttempts().take("nope") is None


def test_an_attempt_works_up_to_ten_minutes_and_not_after() -> None:
    clock = FakeClock()
    attempts = LoginAttempts(clock=clock)
    on_time = attempts.start(RETURN_ADDRESS, BOARD_ADDRESS)
    late = attempts.start(RETURN_ADDRESS, BOARD_ADDRESS)
    clock.seconds += 599
    assert attempts.take(on_time.state) is not None
    clock.seconds += 1
    assert attempts.take(late.state) is None


def test_repr_hides_state_and_verifier() -> None:
    attempts = LoginAttempts()
    started = attempts.start(RETURN_ADDRESS, BOARD_ADDRESS)
    taken = attempts.take(started.state)
    assert taken is not None
    for text in (repr(started), repr(taken)):
        assert started.state not in text
        assert started.code_verifier not in text


def test_a_still_wanted_attempt_runs_the_action_once() -> None:
    attempts = LoginAttempts()
    taken = attempts.take(attempts.start(RETURN_ADDRESS, BOARD_ADDRESS).state)
    assert taken is not None
    saved: list[str] = []
    assert save_with(attempts, taken, lambda: saved.append("once")) == LoginOutcome.SAVED
    assert save_with(attempts, taken, lambda: saved.append("twice")) == LoginOutcome.FORGOTTEN
    assert saved == ["once"]


def test_forgetting_everything_while_an_attempt_is_being_exchanged_stops_its_save() -> None:
    attempts = LoginAttempts()
    taken = attempts.take(attempts.start(RETURN_ADDRESS, BOARD_ADDRESS).state)
    assert taken is not None
    attempts.forget_everything()
    ran: list[str] = []
    assert save_with(attempts, taken, lambda: ran.append("saved")) == LoginOutcome.FORGOTTEN
    assert ran == []


def test_a_failed_exchange_can_be_finished_and_then_nothing_is_saved() -> None:
    attempts = LoginAttempts()
    taken = attempts.take(attempts.start(RETURN_ADDRESS, BOARD_ADDRESS).state)
    assert taken is not None
    attempts.end_attempt(taken)
    assert save_with(attempts, taken, lambda: None) == LoginOutcome.FORGOTTEN


def test_forgetting_everything_removes_unused_attempts() -> None:
    attempts = LoginAttempts()
    started = attempts.start(RETURN_ADDRESS, BOARD_ADDRESS)
    attempts.forget_everything()
    assert attempts.take(started.state) is None


def test_a_waiting_login_is_held_once_and_a_newer_one_replaces_it() -> None:
    attempts = LoginAttempts()
    first = attempts.take(attempts.start(RETURN_ADDRESS, BOARD_ADDRESS).state)
    second = attempts.take(attempts.start(RETURN_ADDRESS, BOARD_ADDRESS).state)
    assert first is not None and second is not None
    assert (
        hold_for_switch(attempts, first, make_waiting_login("old"))
        == LoginOutcome.WAITING_FOR_SWITCH
    )
    assert (
        hold_for_switch(attempts, second, make_waiting_login("new"))
        == LoginOutcome.WAITING_FOR_SWITCH
    )
    assert switch_and_read_token(attempts) == "new"
    assert switch_and_read_token(attempts) is None


def test_a_waiting_login_expires_after_ten_minutes() -> None:
    clock = FakeClock()
    attempts = LoginAttempts(clock=clock)
    taken = attempts.take(attempts.start(RETURN_ADDRESS, BOARD_ADDRESS).state)
    assert taken is not None
    hold_for_switch(attempts, taken, make_waiting_login())
    clock.seconds += 600
    assert switch_and_read_token(attempts) is None


def test_a_login_from_a_forgotten_attempt_is_not_held() -> None:
    attempts = LoginAttempts()
    taken = attempts.take(attempts.start(RETURN_ADDRESS, BOARD_ADDRESS).state)
    assert taken is not None
    attempts.forget_everything()
    assert hold_for_switch(attempts, taken, make_waiting_login()) == LoginOutcome.FORGOTTEN
    assert switch_and_read_token(attempts) is None


def test_forgetting_everything_drops_the_waiting_login() -> None:
    attempts = LoginAttempts()
    taken = attempts.take(attempts.start(RETURN_ADDRESS, BOARD_ADDRESS).state)
    assert taken is not None
    hold_for_switch(attempts, taken, make_waiting_login())
    attempts.forget_everything()
    assert switch_and_read_token(attempts) is None


def test_the_waiting_login_hides_its_tokens_in_repr() -> None:
    assert "access-1" not in repr(make_waiting_login())
    assert "refresh-1" not in repr(make_waiting_login())


def test_looking_at_the_waiting_login_does_not_use_it_up() -> None:
    attempts = LoginAttempts()
    taken = attempts.take(attempts.start(RETURN_ADDRESS, BOARD_ADDRESS).state)
    assert taken is not None
    hold_for_switch(attempts, taken, make_waiting_login("kept"))
    for _ in range(2):
        looked_at = attempts.peek_waiting_login()
        assert looked_at is not None
        assert looked_at.login.access_token == "kept"
    assert switch_and_read_token(attempts) == "kept"
    assert attempts.peek_waiting_login() is None


def test_the_waiting_login_is_not_shown_after_ten_minutes() -> None:
    clock = FakeClock()
    attempts = LoginAttempts(clock=clock)
    taken = attempts.take(attempts.start(RETURN_ADDRESS, BOARD_ADDRESS).state)
    assert taken is not None
    hold_for_switch(attempts, taken, make_waiting_login())
    clock.seconds += 599
    assert attempts.peek_waiting_login() is not None
    clock.seconds += 1
    assert attempts.peek_waiting_login() is None
    assert switch_and_read_token(attempts) is None


def test_a_saved_login_clears_the_channel_waiting_for_switch() -> None:
    attempts = LoginAttempts()
    to_other_channel = attempts.take(attempts.start(RETURN_ADDRESS, BOARD_ADDRESS).state)
    assert to_other_channel is not None
    assert (
        hold_for_switch(attempts, to_other_channel, make_waiting_login())
        == LoginOutcome.WAITING_FOR_SWITCH
    )
    log_in_again = attempts.take(attempts.start(RETURN_ADDRESS, BOARD_ADDRESS).state)
    assert log_in_again is not None
    assert save_with(attempts, log_in_again, lambda: None) == LoginOutcome.SAVED
    assert attempts.peek_waiting_login() is None


def test_a_failed_switch_save_keeps_the_waiting_login() -> None:
    attempts = LoginAttempts()
    taken = attempts.take(attempts.start(RETURN_ADDRESS, BOARD_ADDRESS).state)
    assert taken is not None
    hold_for_switch(attempts, taken, make_waiting_login("kept"))

    def failing_save(waiting_login: WaitingLogin) -> None:
        raise RuntimeError("the database went away")

    with pytest.raises(RuntimeError):
        attempts.save_waiting_login_for_switch(failing_save)
    assert switch_and_read_token(attempts) == "kept"


def test_a_failed_login_save_leaves_the_waiting_login_alone() -> None:
    attempts = LoginAttempts()
    first = attempts.take(attempts.start(RETURN_ADDRESS, BOARD_ADDRESS).state)
    second = attempts.take(attempts.start(RETURN_ADDRESS, BOARD_ADDRESS).state)
    assert first is not None and second is not None
    hold_for_switch(attempts, first, make_waiting_login("kept"))

    def failing_save() -> WaitingLogin | None:
        raise RuntimeError("the database went away")

    with pytest.raises(RuntimeError):
        attempts.save_login_if_still_wanted(second, failing_save)
    assert switch_and_read_token(attempts) == "kept"


def test_an_expired_waiting_login_is_deleted_when_found_not_just_hidden() -> None:
    clock = FakeClock()
    attempts = LoginAttempts(clock=clock)
    taken = attempts.take(attempts.start(RETURN_ADDRESS, BOARD_ADDRESS).state)
    assert taken is not None
    hold_for_switch(attempts, taken, make_waiting_login())
    clock.seconds += 600
    assert attempts.peek_waiting_login() is None
    clock.seconds -= 600  # if it had only been hidden, it would be visible again
    assert attempts.peek_waiting_login() is None


def test_an_attempt_started_for_a_video_remembers_its_brief() -> None:
    attempts = LoginAttempts()
    started = attempts.start(RETURN_ADDRESS, BOARD_ADDRESS, brief_id="b_video")

    attempt = attempts.take(started.state)

    assert attempt is not None
    assert attempt.brief_id == "b_video"


def test_an_attempt_started_from_the_connected_accounts_page_has_no_brief() -> None:
    attempts = LoginAttempts()
    started = attempts.start(RETURN_ADDRESS, BOARD_ADDRESS)

    attempt = attempts.take(started.state)

    assert attempt is not None
    assert attempt.brief_id is None
