"""Simone as it runs with local prompts and no Langfuse account, for tests."""

from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from langfuse._client.resource_manager import LangfuseResourceManager

from core.config import Settings, load_settings

LANGFUSE_VARIABLE_NAMES = ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL")
ENVIRON_WITHOUT_LANGFUSE = {
    "OPENROUTER_API_KEY": "or-key",
    "EXA_API_KEY": "exa-key",
    "DATABASE_URL": "postgresql://simone:simone@127.0.0.1:5433/simone_test",
    "SIMONE_USE_LOCAL_PROMPTS": "true",
}


def settings_without_langfuse() -> Settings:
    return load_settings(ENVIRON_WITHOUT_LANGFUSE)


@contextmanager
def no_langfuse_in_this_process(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Forget the Langfuse clients other tests made (the SDK keeps them for the whole process)
    and any Langfuse variables, then forget the ones made meanwhile."""
    LangfuseResourceManager.reset()
    for name in LANGFUSE_VARIABLE_NAMES:
        monkeypatch.delenv(name, raising=False)
    try:
        yield
    finally:
        LangfuseResourceManager.reset()
