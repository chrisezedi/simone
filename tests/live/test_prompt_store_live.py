"""Fetch the real prompts from Langfuse prompt management. Free (no LLM call).

Run: SIMONE_LIVE=1 uv run pytest tests/live/test_prompt_store_live.py -v -s
"""

import pytest

from simone.config import PINS, load_settings_from_env
from simone.llm.client import LLMClient
from simone.pipeline.prompt_store import (
    CROSS_CHECK_PROMPT,
    EXTRACT_PROMPT,
    REFLECT_PROMPT,
    REVISE_PROMPT,
    LangfusePromptSource,
)
from tests.prompt_files import repo_prompt


@pytest.mark.live
def test_every_langfuse_prompt_is_there_and_matches_its_repository_file() -> None:
    client = LLMClient(load_settings_from_env(), PINS)
    source = LangfusePromptSource(client.langfuse)
    names = (EXTRACT_PROMPT, CROSS_CHECK_PROMPT, REFLECT_PROMPT, REVISE_PROMPT)
    fetched = {name: source.get(name) for name in names}
    for name, prompt in fetched.items():
        print(f"\n{prompt.name} v{prompt.version}: {len(prompt.text)} chars")
        assert prompt.name == name
        assert prompt.text.strip()
        assert prompt.version >= 1
        assert prompt.text == repo_prompt(name.removeprefix("simone/"))
    assert "{{criteria}}" in fetched[REFLECT_PROMPT].text
