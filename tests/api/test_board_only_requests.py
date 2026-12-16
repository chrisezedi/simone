"""The shared guard that refuses buttons pressed from other websites."""

from collections.abc import Mapping

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.api.board_only_requests import FOREIGN_ORIGIN_REFUSED, board_only_guard
from core.config import Settings, load_settings

BOARD = "http://localhost:5173"


def make_settings() -> Settings:
    environment: Mapping[str, str] = {
        "OPENROUTER_API_KEY": "k",
        "EXA_API_KEY": "k",
        "LANGFUSE_PUBLIC_KEY": "k",
        "LANGFUSE_SECRET_KEY": "k",
        "LANGFUSE_BASE_URL": "https://example.test",
        "DATABASE_URL": "postgresql://u:p@127.0.0.1:5433/simone_test",
        "SIMONE_PORT": "8001",
        "SIMONE_CORS_ORIGINS": BOARD,
    }
    return load_settings(environment)


def make_client() -> TestClient:
    app = FastAPI()

    @app.post("/press", dependencies=board_only_guard(make_settings()))
    def press() -> dict[str, str]:
        return {"pressed": "yes"}

    return TestClient(app)


def test_the_board_may_press() -> None:
    assert make_client().post("/press", headers={"Origin": BOARD}).status_code == 200


def test_a_request_with_no_origin_may_press() -> None:
    assert make_client().post("/press").status_code == 200


def test_the_servers_own_pages_may_press() -> None:
    for own_address in ("http://localhost:8001", "http://127.0.0.1:8001"):
        assert make_client().post("/press", headers={"Origin": own_address}).status_code == 200


def test_another_website_is_refused_with_403() -> None:
    reply = make_client().post("/press", headers={"Origin": "http://evil.example"})

    assert reply.status_code == 403
    assert reply.json() == {"detail": FOREIGN_ORIGIN_REFUSED}
