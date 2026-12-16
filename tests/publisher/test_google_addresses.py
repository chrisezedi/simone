"""Which Google addresses Simone uses: the real ones, or the pretend ones for tests."""

import pytest

from agents.publisher.google_addresses import (
    TestDatabaseNeedsPretendGoogleError,
    choose_google_addresses,
)
from core.config import load_settings

REQUIRED = {
    "OPENROUTER_API_KEY": "or-secret-123",
    "EXA_API_KEY": "exa-secret-456",
    "LANGFUSE_PUBLIC_KEY": "pk-lf-1",
    "LANGFUSE_SECRET_KEY": "sk-lf-2",
    "LANGFUSE_BASE_URL": "https://cloud.langfuse.com",
    "DATABASE_URL": "postgresql://u:p@localhost:5433/simone",
}


def test_real_google_addresses_are_used_when_no_pretend_address_is_set() -> None:
    addresses = choose_google_addresses(load_settings(REQUIRED))
    assert addresses.login_page == "https://accounts.google.com/o/oauth2/v2/auth"
    assert addresses.token == "https://oauth2.googleapis.com/token"
    assert addresses.youtube_api == "https://www.googleapis.com/youtube/v3"


def test_the_pretend_address_gets_the_same_paths() -> None:
    settings = load_settings({**REQUIRED, "SIMONE_PRETEND_YOUTUBE_URL": "http://127.0.0.1:8002"})
    addresses = choose_google_addresses(settings)
    assert addresses.login_page == "http://127.0.0.1:8002/o/oauth2/v2/auth"
    assert addresses.token == "http://127.0.0.1:8002/token"
    assert addresses.youtube_api == "http://127.0.0.1:8002/youtube/v3"


def test_a_test_database_without_a_pretend_address_never_reaches_real_google() -> None:
    settings = load_settings(
        {**REQUIRED, "DATABASE_URL": "postgresql://u:p@localhost:5433/simone_test"}
    )
    with pytest.raises(TestDatabaseNeedsPretendGoogleError) as raised:
        choose_google_addresses(settings)
    assert "u:p" not in str(raised.value)


def test_a_test_database_with_a_pretend_address_is_fine() -> None:
    settings = load_settings(
        {
            **REQUIRED,
            "DATABASE_URL": "postgresql+psycopg://u:p@localhost:5433/simone_test",
            "SIMONE_PRETEND_YOUTUBE_URL": "http://localhost:8002",
        }
    )
    assert choose_google_addresses(settings).token == "http://localhost:8002/token"


def test_a_database_name_that_only_starts_with_simone_test_is_not_the_test_database() -> None:
    settings = load_settings(
        {**REQUIRED, "DATABASE_URL": "postgresql://u:p@localhost:5433/simone_testing"}
    )
    assert choose_google_addresses(settings).token == "https://oauth2.googleapis.com/token"
