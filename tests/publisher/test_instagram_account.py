"""Which Instagram account the token belongs to, and how long Simone remembers the answer."""

import logging
from collections.abc import Callable

import httpx2
import pytest

from agents.publisher.instagram_account import (
    AccountLookupProblem,
    InstagramAccount,
    RememberedInstagramAccount,
    read_instagram_account,
)
from agents.publisher.instagram_addresses import REAL_INSTAGRAM_ADDRESSES

TOKEN = "secret-token-1"
Answer = Callable[[httpx2.Request], httpx2.Response]
SUBSPACE = InstagramAccount(account_id="178", username="example_account")


def answers(status_code: int, body: object) -> Answer:
    return lambda request: httpx2.Response(status_code, json=body)


def refused_with_code(status_code: int, code: int) -> Answer:
    return answers(status_code, {"error": {"message": f"Bad {TOKEN}", "code": code}})


def times_out(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ReadTimeout("slow")


connected = answers(200, {"data": [{"id": "178", "username": "example_account"}]})
no_account = answers(200, {"data": []})


def read_with(answer: Answer) -> InstagramAccount | AccountLookupProblem:
    return read_instagram_account(
        REAL_INSTAGRAM_ADDRESSES,
        access_token=TOKEN,
        http_client=httpx2.Client(transport=httpx2.MockTransport(answer)),
    )


def test_reads_the_account_with_the_token_only_in_a_header_and_a_four_second_limit() -> None:
    sent: list[httpx2.Request] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return connected(request)

    assert read_with(answer) == SUBSPACE
    [request] = sent
    assert request.url.path == "/v27.0/me/assigned_instagram_accounts"
    assert dict(request.url.params) == {"fields": "id,username"}
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    assert TOKEN not in str(request.url)
    assert request.extensions["timeout"]["read"] == 4.0


@pytest.mark.parametrize(
    ("answer", "problem"),
    [
        (refused_with_code(401, 190), AccountLookupProblem.TOKEN_REFUSED),
        (refused_with_code(400, 190), AccountLookupProblem.TOKEN_REFUSED),
        (refused_with_code(400, 4), AccountLookupProblem.UNREACHABLE),
        (no_account, AccountLookupProblem.NO_ACCOUNT),
        (answers(200, {"data": [{"id": "178"}]}), AccountLookupProblem.UNREACHABLE),
        (answers(200, ["odd"]), AccountLookupProblem.UNREACHABLE),
        (answers(500, {}), AccountLookupProblem.UNREACHABLE),
        (times_out, AccountLookupProblem.UNREACHABLE),
    ],
)
def test_names_the_problem_and_never_logs_the_token(
    answer: Answer, problem: AccountLookupProblem, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    assert read_with(answer) is problem
    assert TOKEN not in caplog.text


class RememberingHarness:
    """A remembered account whose clock and Instagram answers the test sets by hand."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.answer: Answer = connected
        self.requests_sent = 0
        self.remembered = RememberedInstagramAccount(
            REAL_INSTAGRAM_ADDRESSES,
            access_token=TOKEN,
            http_client=httpx2.Client(transport=httpx2.MockTransport(self._reply)),
            clock=lambda: self.now,
        )

    def _reply(self, request: httpx2.Request) -> httpx2.Response:
        self.requests_sent += 1
        return self.answer(request)


@pytest.mark.parametrize(
    ("answer", "seconds_remembered"),
    [
        (connected, 300),
        (refused_with_code(401, 190), 300),
        (times_out, 30),
        (no_account, 30),
    ],
)
def test_an_answer_is_remembered_for_its_time_then_asked_again(
    answer: Answer, seconds_remembered: int
) -> None:
    harness = RememberingHarness()
    harness.answer = answer
    first = harness.remembered.read()
    harness.now += seconds_remembered - 1
    assert harness.remembered.read() == first
    assert harness.requests_sent == 1
    harness.now += 1
    harness.remembered.read()
    assert harness.requests_sent == 2


def test_read_fresh_skips_the_memory_and_its_answer_is_remembered() -> None:
    harness = RememberingHarness()
    assert harness.remembered.read() == SUBSPACE
    harness.answer = refused_with_code(401, 190)
    assert harness.remembered.read_fresh() is AccountLookupProblem.TOKEN_REFUSED
    assert harness.remembered.read() is AccountLookupProblem.TOKEN_REFUSED
    assert harness.requests_sent == 2


def test_the_token_never_shows_when_the_remembered_account_is_printed() -> None:
    assert TOKEN not in repr(RememberingHarness().remembered)
