"""Real Plan calls through LLMClient. Costs well under $0.01.

Run: SIMONE_LIVE=1 uv run pytest tests/live/test_plan_live.py -v -s
"""

from datetime import date

import pytest

from simone.config import PINS, load_settings_from_env
from simone.llm.client import LLMClient
from simone.pipeline.plan import PlanOutput, plan
from simone.pipeline.prompt_store import PLAN_PROMPT, LangfusePromptSource

TOPICS = ["why we procrastinate", "what's new with the iPhone this month"]


@pytest.mark.live
def test_plan_on_real_topics() -> None:
    client = LLMClient(load_settings_from_env(), PINS)
    for topic in TOPICS:
        output = plan(
            topic,
            client,
            today=date.today(),
            prompt=LangfusePromptSource(client.langfuse).get(PLAN_PROMPT),
        )
        print(f"\n=== {topic}\n{output.model_dump_json(indent=2)}")
        assert isinstance(output, PlanOutput)
        assert 4 <= len(output.queries) <= 6
    client.flush()
