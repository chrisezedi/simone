"""The pretend Google and YouTube. Simone swaps Google's hosts for this server's address and keeps
the paths, so every login and lookup it makes can be tried without touching a real account.

Built so far: the login page, the token exchange, the channel lookup and the video upload. All
state (codes, tokens, logins, uploads) lives inside the app that `create_pretend_server`
returns, so every test gets a fresh pretend Google. Later slices add their own routes in
the same style."""

import base64
import hashlib
import html
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import parse_qs, urlencode

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

READONLY_SCOPE = "https://www.googleapis.com/auth/youtube.readonly"
UPLOAD_SCOPE = "https://www.googleapis.com/auth/youtube.upload"
FULL_YOUTUBE_SCOPE = "https://www.googleapis.com/auth/youtube"
ACCESS_TOKEN_LIFETIME_SECONDS = 3599
WRONG_SECRET_THE_TESTS_SEND = "wrong-secret"
REQUIRED_LOGIN_PARAMETERS = (
    "client_id",
    "redirect_uri",
    "response_type",
    "scope",
    "state",
    "code_challenge",
)

Clock = Callable[[], float]
FormValues = dict[str, list[str]]


@dataclass(frozen=True)
class PretendChannel:
    channel_id: str
    title: str
    handle: str | None


@dataclass(frozen=True)
class PretendAccount:
    key: str
    label: str
    channel: PretendChannel | None


ACCOUNTS = (
    PretendAccount(
        "subspace",
        "Channel: subspace (@example_channel)",
        PretendChannel("UC-pretend-subspace", "subspace", "@example_channel"),
    ),
    PretendAccount(
        "second",
        "Channel: Second channel (@second_channel)",
        PretendChannel("UC-pretend-second", "Second channel", "@second_channel"),
    ),
    PretendAccount(
        "no_handle",
        "Channel with no handle",
        PretendChannel("UC-pretend-no-handle", "Channel with no handle", None),
    ),
    PretendAccount("no_channel", "Google account with no YouTube channel", None),
)

# (form value, label, seconds or None when the reply says nothing about it)
LOGIN_LIFETIMES = (
    ("604800", "7 days", 604800),
    ("86400", "1 day", 86400),
    ("10", "10 seconds", 10),
    ("not_stated", "not stated", None),
)


@dataclass(frozen=True)
class LoginTerms:
    """What the person chose on the login page, kept with the code and the tokens."""

    client_id: str
    account_key: str
    granted_scopes: tuple[str, ...]
    refresh_lifetime_seconds: int | None
    gives_refresh_token: bool


@dataclass(frozen=True)
class IssuedCode:
    terms: LoginTerms
    redirect_uri: str
    code_challenge: str


@dataclass(frozen=True)
class IssuedAccessToken:
    terms: LoginTerms
    expires_at: float


@dataclass(frozen=True)
class IssuedRefreshToken:
    terms: LoginTerms
    expires_at: float | None


@dataclass
class PretendUpload:
    """One upload as YouTube got it: the details first, then the file."""

    details: dict[str, object]
    expected_size: int
    received: bytes | None = None


@dataclass
class PretendGoogleState:
    clock: Clock
    codes: dict[str, IssuedCode]
    access_tokens: dict[str, IssuedAccessToken]
    refresh_tokens: dict[str, IssuedRefreshToken]
    uploads: dict[str, PretendUpload]


def parse_form_body(body: bytes) -> FormValues:
    return parse_qs(body.decode(), keep_blank_values=True)


def first_value(values: FormValues, name: str) -> str:
    return values.get(name, [""])[0]


def google_error(status_code: int, error: str, description: str) -> JSONResponse:
    return JSONResponse({"error": error, "error_description": description}, status_code=status_code)


def youtube_error(status_code: int, status: str, reason: str, message: str) -> JSONResponse:
    details = {"message": message, "domain": "global", "reason": reason}
    body = {
        "error": {"code": status_code, "message": message, "errors": [details], "status": status}
    }
    return JSONResponse(body, status_code=status_code)


def code_challenge_for(code_verifier: str) -> str:
    digest = hashlib.sha256(code_verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


# An unknown key falls back to the first account, because a hand-edited form post should still
# give a working login rather than an error page; the pretend Google only has to be forgiving.
def find_account_or_first(account_key: str) -> PretendAccount:
    return next((account for account in ACCOUNTS if account.key == account_key), ACCOUNTS[0])


def new_secret_value(prefix: str) -> str:
    return f"{prefix}-{secrets.token_urlsafe(24)}"


# --- login page -----------------------------------------------------------------------------


def missing_login_parameters(values: FormValues) -> list[str]:
    missing = [name for name in REQUIRED_LOGIN_PARAMETERS if not first_value(values, name)]
    if first_value(values, "response_type") not in ("", "code"):
        missing.append("response_type=code")
    if first_value(values, "code_challenge_method") != "S256":
        missing.append("code_challenge_method=S256")
    return missing


def bad_login_request_page(problems: list[str]) -> HTMLResponse:
    text = html.escape(", ".join(problems))
    page = f"<h1>Pretend Google: bad request</h1><p>Missing or wrong: {text}</p>"
    return HTMLResponse(page, status_code=400)


def hidden_field(name: str, value: str) -> str:
    return f'<input type="hidden" name="{html.escape(name)}" value="{html.escape(value)}">'


def radio_choice(name: str, value: str, label: str, checked: bool) -> str:
    ticked = " checked" if checked else ""
    field_id = html.escape(f"{name}-{value}")
    return (
        f'<div><input type="radio" id="{field_id}" name="{name}" value="{html.escape(value)}"'
        f'{ticked}> <label for="{field_id}">{html.escape(label)}</label></div>'
    )


def scope_checkbox(index: int, scope: str) -> str:
    field_id = f"granted-scope-{index}"
    return (
        f'<div><input type="checkbox" id="{field_id}" name="granted_scope" '
        f'value="{html.escape(scope)}" checked> <label for="{field_id}">{html.escape(scope)}'
        "</label></div>"
    )


def fieldset(legend: str, choices: list[str]) -> str:
    return f"<fieldset><legend>{html.escape(legend)}</legend>{''.join(choices)}</fieldset>"


def login_form_page(values: FormValues) -> str:
    kept = [*REQUIRED_LOGIN_PARAMETERS, "code_challenge_method"]
    hidden = "".join(hidden_field(name, first_value(values, name)) for name in kept)
    scopes = first_value(values, "scope").split()
    accounts = [
        radio_choice("account", account.key, account.label, position == 0)
        for position, account in enumerate(ACCOUNTS)
    ]
    scope_boxes = [scope_checkbox(index, scope) for index, scope in enumerate(scopes)]
    lifetimes = [
        radio_choice("lifetime", value, label, position == 0)
        for position, (value, label, _seconds) in enumerate(LOGIN_LIFETIMES)
    ]
    long_lived = [
        radio_choice("long_lived", "yes", "Yes, give a long-lived login", True),
        radio_choice("long_lived", "no", "No, give only a short access token", False),
    ]
    app_name = html.escape(first_value(values, "client_id"))
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<title>Pretend Google sign-in</title></head><body><main>"
        "<h1>Pretend Google sign-in</h1>"
        "<p>This is a pretend Google for tests. It is not Google and holds no real accounts.</p>"
        f"<p>App <strong>{app_name}</strong> asks for access.</p>"
        f'<form method="post" action="/o/oauth2/v2/auth">{hidden}'
        f"{fieldset('Choose an account', accounts)}"
        f"{fieldset('Permissions to give', scope_boxes)}"
        f"{fieldset('How long the login lasts', lifetimes)}"
        f"{fieldset('Is a long-lived login given', long_lived)}"
        '<button type="submit" name="decision" value="allow">Allow</button> '
        '<button type="submit" name="decision" value="cancel">Cancel</button>'
        "</form></main></body></html>"
    )


def show_login_page(values: FormValues) -> HTMLResponse:
    problems = missing_login_parameters(values)
    if problems:
        return bad_login_request_page(problems)
    return HTMLResponse(login_form_page(values))


def return_to_app(redirect_uri: str, outcome: dict[str, str]) -> RedirectResponse:
    separator = "&" if "?" in redirect_uri else "?"
    return RedirectResponse(f"{redirect_uri}{separator}{urlencode(outcome)}", status_code=303)


def terms_from_form(values: FormValues) -> LoginTerms:
    lifetime_seconds = {value: seconds for value, _, seconds in LOGIN_LIFETIMES}
    return LoginTerms(
        client_id=first_value(values, "client_id"),
        account_key=find_account_or_first(first_value(values, "account")).key,
        granted_scopes=tuple(values.get("granted_scope", [])),
        refresh_lifetime_seconds=lifetime_seconds.get(first_value(values, "lifetime")),
        gives_refresh_token=first_value(values, "long_lived") == "yes",
    )


def decide_login(pretend_google: PretendGoogleState, values: FormValues) -> Response:
    problems = missing_login_parameters(values)
    if problems:
        return bad_login_request_page(problems)
    redirect_uri = first_value(values, "redirect_uri")
    if first_value(values, "decision") != "allow":
        outcome = {"error": "access_denied", "state": first_value(values, "state")}
        return return_to_app(redirect_uri, outcome)
    terms = terms_from_form(values)
    code = new_secret_value("pretend-code")
    pretend_google.codes[code] = IssuedCode(
        terms, redirect_uri, first_value(values, "code_challenge")
    )
    outcome = {
        "code": code,
        "state": first_value(values, "state"),
        "scope": " ".join(terms.granted_scopes),
    }
    return return_to_app(redirect_uri, outcome)


# --- token endpoint -------------------------------------------------------------------------


def issue_access_token(pretend_google: PretendGoogleState, terms: LoginTerms) -> str:
    token = new_secret_value("pretend-access")
    expires_at = pretend_google.clock() + ACCESS_TOKEN_LIFETIME_SECONDS
    pretend_google.access_tokens[token] = IssuedAccessToken(terms, expires_at)
    return token


def issue_refresh_token(
    pretend_google: PretendGoogleState, terms: LoginTerms
) -> tuple[str, float | None]:
    token = new_secret_value("pretend-refresh")
    lifetime = terms.refresh_lifetime_seconds
    expires_at = None if lifetime is None else pretend_google.clock() + lifetime
    pretend_google.refresh_tokens[token] = IssuedRefreshToken(terms, expires_at)
    return token, expires_at


def seconds_left(pretend_google: PretendGoogleState, expires_at: float) -> int:
    return int(expires_at - pretend_google.clock())


def token_reply_fields(
    pretend_google: PretendGoogleState, terms: LoginTerms
) -> dict[str, str | int]:
    return {
        "access_token": issue_access_token(pretend_google, terms),
        "expires_in": ACCESS_TOKEN_LIFETIME_SECONDS,
        "scope": " ".join(terms.granted_scopes),
        "token_type": "Bearer",
    }


def exchange_authorization_code(
    pretend_google: PretendGoogleState, values: FormValues
) -> JSONResponse:
    issued = pretend_google.codes.pop(
        first_value(values, "code"), None
    )  # popping makes it work once
    if issued is None:
        return google_error(400, "invalid_grant", "Malformed auth code.")
    verifier_matches = (
        code_challenge_for(first_value(values, "code_verifier")) == issued.code_challenge
    )
    if not (
        verifier_matches
        and first_value(values, "client_id") == issued.terms.client_id
        and first_value(values, "redirect_uri") == issued.redirect_uri
    ):
        return google_error(400, "invalid_grant", "Bad Request")
    reply = token_reply_fields(pretend_google, issued.terms)
    if issued.terms.gives_refresh_token:
        refresh_token, expires_at = issue_refresh_token(pretend_google, issued.terms)
        reply["refresh_token"] = refresh_token
        if expires_at is not None:
            reply["refresh_token_expires_in"] = seconds_left(pretend_google, expires_at)
    return JSONResponse(reply)


def exchange_refresh_token(pretend_google: PretendGoogleState, values: FormValues) -> JSONResponse:
    issued = pretend_google.refresh_tokens.get(first_value(values, "refresh_token"))
    if issued is None:
        return google_error(400, "invalid_grant", "Bad Request")
    if first_value(values, "client_id") != issued.terms.client_id:
        return google_error(401, "unauthorized_client", "Unauthorized")
    if issued.expires_at is not None and pretend_google.clock() >= issued.expires_at:
        return google_error(400, "invalid_grant", "Token has been expired or revoked.")
    reply = token_reply_fields(pretend_google, issued.terms)
    if issued.expires_at is not None:
        reply["refresh_token_expires_in"] = seconds_left(pretend_google, issued.expires_at)
    return JSONResponse(reply)


def handle_token_request(pretend_google: PretendGoogleState, values: FormValues) -> JSONResponse:
    if first_value(values, "client_secret") == WRONG_SECRET_THE_TESTS_SEND:
        return google_error(401, "invalid_client", "Unauthorized")
    grant_type = first_value(values, "grant_type")
    if grant_type == "authorization_code":
        return exchange_authorization_code(pretend_google, values)
    if grant_type == "refresh_token":
        return exchange_refresh_token(pretend_google, values)
    return google_error(400, "unsupported_grant_type", "Invalid grant_type.")


# --- YouTube channel lookup -----------------------------------------------------------------


def bearer_token_from(request: Request) -> str:
    header = request.headers.get("authorization", "")
    prefix = "Bearer "
    return header[len(prefix) :] if header.startswith(prefix) else ""


def channel_item(channel: PretendChannel) -> dict[str, object]:
    snippet = {"title": channel.title}
    if channel.handle is not None:
        snippet["customUrl"] = channel.handle
    return {"kind": "youtube#channel", "id": channel.channel_id, "snippet": snippet}


def list_my_channel(pretend_google: PretendGoogleState, request: Request) -> JSONResponse:
    issued = pretend_google.access_tokens.get(bearer_token_from(request))
    if issued is None or pretend_google.clock() >= issued.expires_at:
        return youtube_error(401, "UNAUTHENTICATED", "authError", "Invalid Credentials")
    scopes = issued.terms.granted_scopes
    if READONLY_SCOPE not in scopes and FULL_YOUTUBE_SCOPE not in scopes:
        return youtube_error(
            403,
            "PERMISSION_DENIED",
            "insufficientPermissions",
            "Request had insufficient authentication scopes.",
        )
    channel = find_account_or_first(issued.terms.account_key).channel
    reply: dict[str, object] = {"kind": "youtube#channelListResponse"}
    if channel is not None:
        reply["items"] = [channel_item(channel)]
    return JSONResponse(reply)


# --- video upload ----------------------------------------------------------------------------


def upload_refusal(pretend_google: PretendGoogleState, request: Request) -> JSONResponse | None:
    issued = pretend_google.access_tokens.get(bearer_token_from(request))
    if issued is None or pretend_google.clock() >= issued.expires_at:
        return youtube_error(401, "UNAUTHENTICATED", "authError", "Invalid Credentials")
    if not {UPLOAD_SCOPE, FULL_YOUTUBE_SCOPE} & set(issued.terms.granted_scopes):
        return youtube_error(
            403, "PERMISSION_DENIED", "insufficientPermissions", "Insufficient scopes."
        )
    return None


def start_upload(
    pretend_google: PretendGoogleState, request: Request, details: dict[str, object]
) -> Response:
    refusal = upload_refusal(pretend_google, request)
    if refusal is not None:
        return refusal
    youtube_video_id = secrets.token_urlsafe(8)  # 11 characters, like a real one
    expected_size = int(request.headers["x-upload-content-length"])
    pretend_google.uploads[youtube_video_id] = PretendUpload(details, expected_size)
    address = f"{request.base_url}upload/youtube/v3/videos/{youtube_video_id}"
    return Response(status_code=200, headers={"location": address})


def receive_file(
    pretend_google: PretendGoogleState, request: Request, youtube_video_id: str, content: bytes
) -> JSONResponse:
    refusal = upload_refusal(pretend_google, request)
    if refusal is not None:
        return refusal
    upload = pretend_google.uploads.get(youtube_video_id)
    if upload is None:
        return youtube_error(404, "NOT_FOUND", "notFound", "No such upload.")
    if len(content) != upload.expected_size:
        return youtube_error(400, "INVALID_ARGUMENT", "badContent", "The file is incomplete.")
    upload.received = content
    return JSONResponse({"kind": "youtube#video", "id": youtube_video_id, **upload.details})


# --- the app --------------------------------------------------------------------------------


def create_pretend_server(clock: Clock = time.time) -> FastAPI:
    """Build a fresh pretend Google and YouTube. `clock` can be replaced so tests can skip time."""
    pretend_google = PretendGoogleState(
        clock=clock, codes={}, access_tokens={}, refresh_tokens={}, uploads={}
    )
    app = FastAPI(title="Pretend Google and YouTube", docs_url=None, redoc_url=None)

    @app.get("/o/oauth2/v2/auth")
    def login_page(request: Request) -> HTMLResponse:
        return show_login_page(parse_qs(str(request.url.query), keep_blank_values=True))

    @app.post("/o/oauth2/v2/auth")
    async def login_decision(request: Request) -> Response:
        return decide_login(pretend_google, parse_form_body(await request.body()))

    @app.post("/token")
    async def token(request: Request) -> JSONResponse:
        return handle_token_request(pretend_google, parse_form_body(await request.body()))

    @app.get("/youtube/v3/channels")
    def channels(request: Request) -> JSONResponse:
        return list_my_channel(pretend_google, request)

    @app.post("/upload/youtube/v3/videos")
    async def upload_details(request: Request) -> Response:
        details: dict[str, object] = await request.json()
        return start_upload(pretend_google, request, details)

    @app.put("/upload/youtube/v3/videos/{youtube_video_id}")
    async def upload_file(request: Request, youtube_video_id: str) -> JSONResponse:
        return receive_file(pretend_google, request, youtube_video_id, await request.body())

    # Lets a test, or someone trying the board by hand, see what "YouTube" received.
    @app.get("/pretend/uploads")
    def uploads() -> JSONResponse:
        return JSONResponse(
            [
                {
                    "id": youtube_video_id,
                    "details": upload.details,
                    "received_bytes": None if upload.received is None else len(upload.received),
                }
                for youtube_video_id, upload in pretend_google.uploads.items()
            ]
        )

    return app
