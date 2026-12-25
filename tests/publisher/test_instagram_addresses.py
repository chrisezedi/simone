"""Which Instagram addresses Simone uses: the real ones, or the pretend ones for tests."""

import pytest

from agents.publisher.instagram_addresses import (
    InstagramAddresses,
    TestDatabaseNeedsPretendInstagramError,
    choose_instagram_addresses,
)
from core.config import load_settings
from tests.publisher.test_google_addresses import REQUIRED

TEST_DATABASE = {"DATABASE_URL": "postgresql://u:p@localhost:5433/simone_test"}
PRETEND_INSTAGRAM = {"SIMONE_PRETEND_INSTAGRAM_URL": "http://127.0.0.1:8003"}


def test_the_real_addresses_are_used_when_no_pretend_address_is_set() -> None:
    assert choose_instagram_addresses(load_settings(REQUIRED)) == InstagramAddresses(
        graph="https://graph.facebook.com/v27.0",
        file_upload="https://rupload.facebook.com/ig-api-upload/v27.0",
    )


def test_the_pretend_address_gets_the_same_paths_even_with_the_test_database() -> None:
    settings = load_settings({**REQUIRED, **TEST_DATABASE, **PRETEND_INSTAGRAM})
    assert choose_instagram_addresses(settings) == InstagramAddresses(
        graph="http://127.0.0.1:8003/v27.0",
        file_upload="http://127.0.0.1:8003/ig-api-upload/v27.0",
    )


def test_a_test_database_without_a_pretend_address_never_reaches_real_instagram() -> None:
    settings = load_settings({**REQUIRED, **TEST_DATABASE})
    with pytest.raises(TestDatabaseNeedsPretendInstagramError) as raised:
        choose_instagram_addresses(settings)
    assert "u:p" not in str(raised.value)
