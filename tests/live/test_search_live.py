"""Real Plan + Search with real clients. Costs about $0.04 (Exa ~$0.035 + a cheap Plan call).

Run: SIMONE_LIVE=1 uv run pytest tests/live/test_search_live.py -v -s
"""

from datetime import date

import pytest

from agents.research.pipeline.plan import plan
from agents.research.pipeline.search_stage import run_search
from agents.research.search.exa_search import ExaSearch
from core.config import PINS, load_settings_from_env
from core.llm.client import LLMClient
from core.prompt_store import PLAN_PROMPT, LangfusePromptSource

TOPIC = "why we procrastinate"


@pytest.mark.live
def test_plan_then_search_on_a_real_topic() -> None:
    settings = load_settings_from_env()
    client = LLMClient(settings, PINS)
    planned = plan(
        TOPIC,
        client,
        today=date.today(),
        prompt=LangfusePromptSource(client.langfuse).get(PLAN_PROMPT),
    )
    print(f"\n==={TOPIC} ({planned.topic_type}, {planned.topic_type_confidence})")
    for query in planned.queries:
        print(f"query: {query}")
    result = run_search(planned.queries, ExaSearch(settings.exa_api_key, PINS))
    for source in result.sources:
        print(
            f"{source.id} | {source.publisher} | {source.title} | {source.url} | "
            f"{source.published_date} | {source.author} | text={len(source.text)}"
        )
    print(f"total exa cost: {result.cost_dollars}")
    client.flush()
    assert result.sources
    assert len(result.sources) <= 8
