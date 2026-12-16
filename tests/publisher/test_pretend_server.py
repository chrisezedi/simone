"""The pretend Google and YouTube used by publisher tests: login page, token exchange and the
channel lookup behave like the real ones, with nothing sent to the internet."""

import base64
import hashlib
from urllib.parse import parse_qs, urlencode, urlparse

import pytest
from fastapi.testclient import TestClient

from tests.pretend_youtube.pretend_server import create_pretend_server

CLIENT_ID = "client-one"
OTHER_CLIENT_ID = "client-two"
RETURN_ADDRESS = "http://localhost:8001/connected-accounts/youtube/callback"
READONLY_SCOPE = "https://www.googleapis.com/auth/youtube.readonly"
UPLOAD_SCOPE = "https://www.googleapis.com/auth/youtube.upload"
CODE_VERIFIER = "a-long-random-verifier-string-that-is-long-enough-0123456789"
CODE_CHALLENGE = (
    base64.urlsafe_b64encode(hashlib.sha256(CODE_VERIFIER.encode()).digest()).decode().rstrip("=")
)


class FakeClock:
    """A clock the test moves forward by hand."""

    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def client(clock: FakeClock) -> TestClient:
    return TestClient(create_pretend_server(clock), follow_redirects=False)


def login_query(**changes: str) -> dict[str, str]:
    query = {
        "client_id": CLIENT_ID,
        "redirect_uri": RETURN_ADDRESS,
        "response_type": "code",
        "scope": f"{READONLY_SCOPE} {UPLOAD_SCOPE}",
        "state": "state-123",
        "code_challenge": CODE_CHALLENGE,
        "code_challenge_method": "S256",
    }
    query.update(changes)
    return query


def decide(
    client: TestClient,
    decision: str = "allow",
    account: str = "subspace",
    lifetime: str = "604800",
    long_lived: str = "yes",
    granted_scopes: tuple[str, ...] = (READONLY_SCOPE, UPLOAD_SCOPE),
    **query_changes: str,
) -> dict[str, list[str]]:
    """Submit the login form the way a browser would; return the return address's query."""
    form = {
        **login_query(**query_changes),
        "decision": decision,
        "account": account,
        "lifetime": lifetime,
        "long_lived": long_lived,
    }
    body = urlencode(list(form.items()) + [("granted_scope", scope) for scope in granted_scopes])
    response = client.post(
        "/o/oauth2/v2/auth",
        content=body,
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert response.status_code == 303
    return parse_qs(urlparse(response.headers["location"]).query)


def exchange_code(client: TestClient, code: str, **changes: str) -> "PretendServerReply":
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "client_id": CLIENT_ID,
        "client_secret": "secret",
        "redirect_uri": RETURN_ADDRESS,
        "code_verifier": CODE_VERIFIER,
    }
    form.update(changes)
    response = client.post("/token", data=form)
    return PretendServerReply(response.status_code, response.json())


def refresh(client: TestClient, refresh_token: str, **changes: str) -> "PretendServerReply":
    form = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": CLIENT_ID,
        "client_secret": "secret",
    }
    form.update(changes)
    response = client.post("/token", data=form)
    return PretendServerReply(response.status_code, response.json())


class PretendServerReply:
    def __init__(self, status_code: int, body: dict[str, object]) -> None:
        self.status_code = status_code
        self.body = body


def log_in(
    client: TestClient,
    account: str = "subspace",
    lifetime: str = "604800",
    long_lived: str = "yes",
    granted_scopes: tuple[str, ...] = (READONLY_SCOPE, UPLOAD_SCOPE),
) -> dict[str, object]:
    """Log in with the given form choices and return the token reply body."""
    query = decide(client, "allow", account, lifetime, long_lived, granted_scopes)
    reply = exchange_code(client, query["code"][0])
    assert reply.status_code == 200, reply.body
    return reply.body


def lookup_channel(client: TestClient, access_token: str) -> "PretendServerReply":
    response = client.get(
        "/youtube/v3/channels",
        params={"part": "snippet", "mine": "true"},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    return PretendServerReply(response.status_code, response.json())


class TestLoginPage:
    def test_shows_a_labelled_form_that_says_it_is_pretend(self, client: TestClient) -> None:
        response = client.get("/o/oauth2/v2/auth", params=login_query())
        assert response.status_code == 200
        page = response.text
        assert "pretend" in page.lower()
        for label in ["subspace", "Second channel", "no handle", "no YouTube channel"]:
            assert label in page
        assert READONLY_SCOPE in page and UPLOAD_SCOPE in page
        assert page.count("checked") >= 3  # both permissions plus the first choices
        for label in ["7 days", "1 day", "10 seconds", "not stated", "Allow", "Cancel"]:
            assert label in page

    @pytest.mark.parametrize(
        "missing",
        ["client_id", "redirect_uri", "response_type", "scope", "state", "code_challenge"],
    )
    def test_refuses_with_400_when_a_parameter_is_missing(
        self, client: TestClient, missing: str
    ) -> None:
        query = login_query()
        del query[missing]
        assert client.get("/o/oauth2/v2/auth", params=query).status_code == 400

    def test_refuses_a_plain_code_challenge_method(self, client: TestClient) -> None:
        response = client.get(
            "/o/oauth2/v2/auth", params=login_query(code_challenge_method="plain")
        )
        assert response.status_code == 400

    def test_refuses_a_response_type_other_than_code(self, client: TestClient) -> None:
        assert (
            client.get("/o/oauth2/v2/auth", params=login_query(response_type="token")).status_code
            == 400
        )


class TestLoginDecision:
    def test_allow_returns_code_state_and_scope(self, client: TestClient) -> None:
        query = decide(client)
        assert query["state"] == ["state-123"]
        assert query["code"][0]
        assert query["scope"] == [f"{READONLY_SCOPE} {UPLOAD_SCOPE}"]

    def test_cancel_returns_access_denied_and_state(self, client: TestClient) -> None:
        query = decide(client, decision="cancel")
        assert query == {"error": ["access_denied"], "state": ["state-123"]}


class TestAuthorizationCodeExchange:
    def test_full_reply_has_every_field(self, client: TestClient) -> None:
        body = log_in(client)
        assert body["expires_in"] == 3599
        assert body["token_type"] == "Bearer"
        assert body["refresh_token"]
        assert body["refresh_token_expires_in"] == 604800
        assert body["scope"] == f"{READONLY_SCOPE} {UPLOAD_SCOPE}"

    def test_scope_lists_only_the_ticked_permissions(self, client: TestClient) -> None:
        body = log_in(client, granted_scopes=(UPLOAD_SCOPE,))
        assert body["scope"] == UPLOAD_SCOPE

    def test_no_long_lived_login_leaves_out_both_refresh_fields(self, client: TestClient) -> None:
        body = log_in(client, long_lived="no")
        assert "refresh_token" not in body
        assert "refresh_token_expires_in" not in body

    def test_lifetime_not_stated_leaves_out_only_the_expiry(self, client: TestClient) -> None:
        body = log_in(client, lifetime="not_stated")
        assert body["refresh_token"]
        assert "refresh_token_expires_in" not in body

    def test_a_code_works_only_once(self, client: TestClient) -> None:
        code = decide(client)["code"][0]
        assert exchange_code(client, code).status_code == 200
        second = exchange_code(client, code)
        assert second.status_code == 400
        assert second.body["error"] == "invalid_grant"

    @pytest.mark.parametrize(
        "change",
        [
            {"code": "made-up"},
            {"code_verifier": "the-wrong-verifier-string-the-wrong-verifier-string"},
            {"redirect_uri": "http://localhost:9999/elsewhere"},
            {"client_id": OTHER_CLIENT_ID},
        ],
    )
    def test_wrong_code_verifier_or_return_address_is_invalid_grant(
        self, client: TestClient, change: dict[str, str]
    ) -> None:
        code = decide(client)["code"][0]
        reply = exchange_code(client, **{"code": code, **change})
        assert reply.status_code == 400
        assert reply.body["error"] == "invalid_grant"
        assert "error_description" in reply.body

    def test_the_wrong_secret_is_invalid_client(self, client: TestClient) -> None:
        code = decide(client)["code"][0]
        reply = exchange_code(client, code, client_secret="wrong-secret")
        assert reply.status_code == 401
        assert reply.body["error"] == "invalid_client"


class TestRefreshToken:
    def test_gives_a_new_access_token_with_the_remaining_time(
        self, client: TestClient, clock: FakeClock
    ) -> None:
        first = log_in(client)
        clock.now += 100
        reply = refresh(client, str(first["refresh_token"]))
        assert reply.status_code == 200
        assert reply.body["access_token"] != first["access_token"]
        assert reply.body["expires_in"] == 3599
        assert reply.body["refresh_token_expires_in"] == 604700
        assert "refresh_token" not in reply.body

    def test_ten_second_login_runs_out(self, client: TestClient, clock: FakeClock) -> None:
        first = log_in(client, lifetime="10")
        clock.now += 11
        reply = refresh(client, str(first["refresh_token"]))
        assert reply.status_code == 400
        assert reply.body["error"] == "invalid_grant"

    def test_unknown_refresh_token_is_invalid_grant(self, client: TestClient) -> None:
        reply = refresh(client, "never-issued")
        assert reply.status_code == 400
        assert reply.body["error"] == "invalid_grant"

    def test_another_clients_refresh_token_is_unauthorized_client(self, client: TestClient) -> None:
        first = log_in(client)
        reply = refresh(client, str(first["refresh_token"]), client_id=OTHER_CLIENT_ID)
        assert reply.status_code == 401
        assert reply.body["error"] == "unauthorized_client"

    def test_not_stated_lifetime_never_runs_out_and_omits_the_expiry(
        self, client: TestClient, clock: FakeClock
    ) -> None:
        first = log_in(client, lifetime="not_stated")
        clock.now += 10_000_000
        reply = refresh(client, str(first["refresh_token"]))
        assert reply.status_code == 200
        assert "refresh_token_expires_in" not in reply.body


class TestChannelLookup:
    def test_channel_with_a_handle(self, client: TestClient) -> None:
        token = str(log_in(client, account="subspace")["access_token"])
        reply = lookup_channel(client, token)
        assert reply.status_code == 200
        item = _first_item(reply.body)
        assert item["id"]
        assert item["snippet"] == {"title": "subspace", "customUrl": "@example_channel"}

    def test_second_channel(self, client: TestClient) -> None:
        token = str(log_in(client, account="second")["access_token"])
        item = _first_item(lookup_channel(client, token).body)
        assert item["snippet"] == {"title": "Second channel", "customUrl": "@second_channel"}

    def test_channel_without_a_handle_has_no_custom_url(self, client: TestClient) -> None:
        token = str(log_in(client, account="no_handle")["access_token"])
        item = _first_item(lookup_channel(client, token).body)
        assert "customUrl" not in item["snippet"]
        assert item["snippet"]["title"]

    def test_account_without_a_channel_has_no_items_key(self, client: TestClient) -> None:
        token = str(log_in(client, account="no_channel")["access_token"])
        reply = lookup_channel(client, token)
        assert reply.status_code == 200
        assert "items" not in reply.body

    def test_unknown_token_is_401_in_youtubes_error_shape(self, client: TestClient) -> None:
        reply = lookup_channel(client, "nonsense")
        assert reply.status_code == 401
        error = reply.body["error"]
        assert isinstance(error, dict)
        assert error["code"] == 401
        assert error["errors"]

    def test_login_without_the_readonly_permission_is_403(self, client: TestClient) -> None:
        token = str(log_in(client, granted_scopes=(UPLOAD_SCOPE,))["access_token"])
        reply = lookup_channel(client, token)
        assert reply.status_code == 403
        error = reply.body["error"]
        assert isinstance(error, dict)
        assert error["code"] == 403

    def test_expired_access_token_is_401(self, client: TestClient, clock: FakeClock) -> None:
        token = str(log_in(client)["access_token"])
        clock.now += 3600
        assert lookup_channel(client, token).status_code == 401


def _first_item(body: dict[str, object]) -> dict[str, dict[str, str]]:
    items = body["items"]
    assert isinstance(items, list)
    item = items[0]
    assert isinstance(item, dict)
    return item
