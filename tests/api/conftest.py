"""Fixtures for the API tests that run the app against the pretend Google."""

from collections.abc import Iterator
from contextlib import ExitStack

import pytest
import sqlalchemy as sa
from sqlmodel import Session

from tests.api.test_connected_accounts_api import Harness, HarnessBuilder


@pytest.fixture
def harness_builder(
    session: Session, migrated_engine: sa.Engine, test_database_url: str
) -> Iterator[HarnessBuilder]:
    with ExitStack() as stack:
        yield HarnessBuilder(migrated_engine, test_database_url, session, stack)


@pytest.fixture
def harness(harness_builder: HarnessBuilder) -> Harness:
    return harness_builder.start()
