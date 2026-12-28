"""One setting decides where prompts are read from."""

from pathlib import Path

from core.config import load_settings
from core.local_prompt_source import LocalPromptSource
from core.prompt_source_choice import choose_prompt_source
from core.repository_checked_prompt_source import RepositoryCheckedPromptSource
from tests.local_prompt_mode import ENVIRON_WITHOUT_LANGFUSE, settings_without_langfuse
from tests.test_prompt_sync import FakeLangfuse as FakePromptLangfuse

LANGFUSE_KEYS = {
    "LANGFUSE_PUBLIC_KEY": "pk",
    "LANGFUSE_SECRET_KEY": "sk",
    "LANGFUSE_BASE_URL": "https://cloud.langfuse.com",
}


def test_local_prompts_are_read_from_the_repository() -> None:
    source = choose_prompt_source(settings_without_langfuse(), FakePromptLangfuse())
    assert isinstance(source, LocalPromptSource)
    assert source.get("simone/judge-true").version == 0


def test_without_the_setting_prompts_are_read_from_langfuse(tmp_path: Path) -> None:
    environ = {**ENVIRON_WITHOUT_LANGFUSE, **LANGFUSE_KEYS, "SIMONE_USE_LOCAL_PROMPTS": "false"}
    (tmp_path / "reflect.md").write_bytes(b"Review.")
    langfuse = FakePromptLangfuse(live={"simone/reflect": (4, "Review.")})
    source = choose_prompt_source(load_settings(environ), langfuse, prompts_folder=tmp_path)
    assert isinstance(source, RepositoryCheckedPromptSource)
    assert source.get("simone/reflect").version == 4
