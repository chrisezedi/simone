"""A web page open in the developer's browser must not read Simone's board or press its buttons.

Two guards: requests from another website's address are refused (the ``Origin`` header), and so
are requests addressed to any computer name but this one (the ``Host`` header). The second stops a
website that points its own name at 127.0.0.1, which a browser would treat as the same website.
"""

from collections.abc import Iterator

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from tests.api.test_briefs_api import client_for

METHODS_THAT_CHANGE_SOMETHING = {"POST", "PUT", "PATCH", "DELETE"}


@pytest.fixture
def client(session: object, migrated_engine: sa.Engine) -> Iterator[TestClient]:
    with client_for(migrated_engine) as test_client:
        yield test_client


def test_every_route_that_changes_something_refuses_another_website(client: TestClient) -> None:
    app = client.app
    assert isinstance(app, FastAPI)
    routes = [route for route in app.routes if isinstance(route, APIRoute)]
    changing = [
        (method, route.path)
        for route in routes
        for method in sorted((route.methods or set()) & METHODS_THAT_CHANGE_SOMETHING)
    ]
    assert ("POST", "/briefs") in changing

    answered_a_foreign_website = [
        f"{method} {path}"
        for method, path in changing
        if client.request(
            method,
            path.replace("{", "").replace("}", ""),
            headers={"Origin": "http://evil.example"},
            json={"topic": "Why do cats purr?"},
        ).status_code
        != 403
    ]

    assert answered_a_foreign_website == []


@pytest.mark.parametrize("host", ["evil.example", "evil.example:8000", "localhost.evil.example"])
def test_a_request_addressed_to_another_name_is_refused(client: TestClient, host: str) -> None:
    assert client.get("/briefs", headers={"Host": host}).status_code == 400


@pytest.mark.parametrize("host", ["localhost:8000", "127.0.0.1:8011", "localhost"])
def test_a_request_addressed_to_this_computer_is_answered(client: TestClient, host: str) -> None:
    assert client.get("/briefs", headers={"Host": host}).status_code == 200
