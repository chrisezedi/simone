"""Mark API briefs that passed before the judges gate existed as not passed, and submit each of
their topics again through the running API, so the new brief goes through the gate.

    uv run --env-file .env python -m scripts.replace_ungated_briefs [--apply] [--port 8000]

It finds API briefs that are ``complete``, ``passed`` and were never judged (``judged_with`` is
NULL). Without ``--apply`` it is a dry run: it lists them and the topics it would submit, and
changes nothing. With ``--apply`` it first checks that the API answers on 127.0.0.1, then sets
``passed = false`` on those briefs (each with a ``status_changed`` event, "passed before the gate
existed"; the briefs stay readable) and POSTs each distinct topic once to ``/briefs``. Each
submitted brief costs a normal run. Run it once after deploying the gate; a second run finds
nothing to do.

Exit codes: 0 done (or nothing to do), 2 setup problem: ``DATABASE_URL`` missing, the database
unreachable, the API not answering (nothing is changed), or a topic the API refused after the
briefs were marked (those topics are printed, to submit by hand). Needs only ``DATABASE_URL``,
and the API running for ``--apply``.
"""

import argparse
import sys
from collections.abc import Callable, Sequence
from typing import Protocol

import httpx2
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from core.api.models import CreateBriefResponse
from core.config import ConfigError, read_env_value
from core.db.briefs_repo import (
    PASSED_BEFORE_GATE,
    UngatedBrief,
    list_ungated_passed_briefs,
    unpass_ungated_briefs,
)
from core.db.connection import SessionFactory, make_engine, session_factory

DEFAULT_PORT = 8000
TIMEOUT_SECONDS = 30


class ApiError(Exception):
    """The API did not answer, or refused; the message is safe to print."""


class BriefsApi(Protocol):
    def check(self) -> None: ...  # raises ApiError when the API does not answer
    def submit(self, topic: str) -> str: ...  # the new brief's id; raises ApiError


class HttpBriefsApi:
    """The running Simone API, through ``httpx2``."""

    def __init__(self, client: httpx2.Client) -> None:
        self._client = client

    def check(self) -> None:
        _answered(lambda: self._client.get("/briefs", params={"limit": 1}))

    def submit(self, topic: str) -> str:
        response = _answered(lambda: self._client.post("/briefs", json={"topic": topic}))
        try:
            return CreateBriefResponse.model_validate_json(response.content).id
        except ValidationError:
            raise ApiError("unexpected response") from None


def _answered(send: Callable[[], httpx2.Response]) -> httpx2.Response:
    """The response, or ``ApiError`` when the request failed or was refused."""
    try:
        response = send()
    except httpx2.HTTPError as error:
        raise ApiError(type(error).__name__) from None
    if response.status_code >= 400:
        raise ApiError(f"http {response.status_code}")
    return response


def http_api(port: int) -> BriefsApi:
    client = httpx2.Client(base_url=f"http://127.0.0.1:{port}", timeout=TIMEOUT_SECONDS)
    return HttpBriefsApi(client)


def database_sessions() -> SessionFactory:
    url = read_env_value("DATABASE_URL")
    if url is None:
        raise ConfigError("missing required environment variable DATABASE_URL")
    return session_factory(make_engine(url))


class SetupProblemError(Exception):
    """Something needed before changing anything is missing; the message is safe to print."""


def _list_briefs_that_passed_before_the_gate(factory: SessionFactory) -> list[UngatedBrief]:
    """The API briefs that passed without ever being judged."""
    try:
        with factory() as session:
            return list_ungated_passed_briefs(session)
    except SQLAlchemyError as error:
        raise SetupProblemError(
            f"Setup problem: database unreachable ({type(error).__name__})"
        ) from None


def _print_what_would_be_done(briefs: list[UngatedBrief], topics: list[str]) -> None:
    """Show the briefs found and the topics that would be submitted again."""
    print(f"{len(briefs)} API brief(s) passed before the gate:")
    for brief in briefs:
        print(f"  {brief.id}  {brief.topic}")
    print(f"{len(topics)} topic(s) to submit again:")
    for topic in topics:
        print(f"  {topic}")


def _mark_briefs_not_passed(
    factory: SessionFactory, briefs: list[UngatedBrief]
) -> list[UngatedBrief]:
    """Set ``passed = false`` on the briefs and return the ones that changed."""
    try:
        with factory() as session:
            return unpass_ungated_briefs(
                session, [brief.id for brief in briefs], reason=PASSED_BEFORE_GATE
            )
    except SQLAlchemyError as error:
        raise SetupProblemError(
            f"Setup problem: database unreachable ({type(error).__name__}); nothing changed."
        ) from None


def _submit_topics_again(client: BriefsApi, changed_briefs: list[UngatedBrief]) -> list[str]:
    """Submit each distinct topic once; return the topics the API refused."""
    failed_topics: list[str] = []
    for topic in dict.fromkeys(brief.topic for brief in changed_briefs):
        try:
            print(f"submitted {topic!r}: {client.submit(topic)}")
        except ApiError as error:
            print(f"not submitted: {topic!r} ({error})")
            failed_topics.append(topic)
    return failed_topics


def main(
    argv: Sequence[str] | None = None,
    *,
    sessions: Callable[[], SessionFactory] = database_sessions,
    api: Callable[[int], BriefsApi] = http_api,
) -> int:
    parser = argparse.ArgumentParser(
        description="Mark API briefs that passed before the gate as not passed; resubmit topics."
    )
    parser.add_argument("--apply", action="store_true", help="mark the briefs and submit topics")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="the running API's port")
    args = parser.parse_args(argv)
    apply: bool = args.apply
    port: int = args.port

    try:
        factory = sessions()
        briefs = _list_briefs_that_passed_before_the_gate(factory)
    except ConfigError as error:
        print(f"Setup problem: {error}")
        return 2
    except SetupProblemError as problem:
        print(problem)
        return 2

    if not briefs:
        print("Nothing to do: no API brief passed before the gate.")
        return 0
    topics = list(dict.fromkeys(brief.topic for brief in briefs))
    _print_what_would_be_done(briefs, topics)
    if not apply:
        print(f"Dry run: nothing changed. Add --apply (with the API running on port {port}).")
        return 0

    client = api(port)
    try:
        client.check()
    except ApiError as error:
        print(f"Setup problem: API not reachable on 127.0.0.1:{port} ({error}); nothing changed.")
        return 2
    try:
        changed = _mark_briefs_not_passed(factory, briefs)
    except SetupProblemError as problem:
        print(problem)
        return 2
    print(f"marked {len(changed)} brief(s) not passed")

    failed = _submit_topics_again(client, changed)
    if failed:
        print(f"{len(failed)} topic(s) not submitted: POST them to /briefs by hand.")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
