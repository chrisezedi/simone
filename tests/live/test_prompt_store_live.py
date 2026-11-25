"""Fetch the real reflection prompts from Langfuse prompt management. Free (no LLM call).

Run: SIMONE_LIVE=1 uv run pytest tests/live/test_prompt_store_live.py -v -s
"""

import pytest

from simone.config import PINS, load_settings_from_env
from simone.llm.client import LLMClient
from simone.pipeline.prompt_store import REFLECT_PROMPT, REVISE_PROMPT, LangfusePromptSource


@pytest.mark.live
def test_both_reflection_prompts_are_in_langfuse() -> None:
    client = LLMClient(load_settings_from_env(), PINS)
    source = LangfusePromptSource(client.langfuse)
    reflect = source.get(REFLECT_PROMPT)
    revise = source.get(REVISE_PROMPT)
    for prompt in (reflect, revise):
        print(f"\n{prompt.name} v{prompt.version}: {len(prompt.text)} chars")
        assert prompt.text.strip()
        assert prompt.version >= 1
    assert (reflect.name, revise.name) == (REFLECT_PROMPT, REVISE_PROMPT)
    assert "{{criteria}}" in reflect.text
