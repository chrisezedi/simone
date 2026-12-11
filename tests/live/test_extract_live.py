"""Real Plan + Search + Extract. Costs a few cents (Exa ~$0.035 + Plan + up to 8 Extract calls).

Run: SIMONE_LIVE=1 uv run pytest tests/live/test_extract_live.py -v -s
"""

from datetime import date

import pytest

from agents.research.pipeline.extract import extract_all
from agents.research.pipeline.plan import plan
from agents.research.pipeline.search_stage import run_search
from agents.research.search.exa_search import ExaSearch
from core.config import PINS, load_settings_from_env
from core.llm.client import LLMClient
from core.prompt_store import (
    EXTRACT_FOR_QUESTION_PROMPT,
    PLAN_PROMPT,
    LangfusePromptSource,
)

TOPIC = "why we procrastinate"


@pytest.mark.live
def test_plan_search_extract_on_a_real_topic() -> None:
    settings = load_settings_from_env()
    client = LLMClient(settings, PINS)
    planned = plan(
        TOPIC,
        client,
        today=date.today(),
        prompt=LangfusePromptSource(client.langfuse).get(PLAN_PROMPT),
    )
    found = run_search(planned.queries, ExaSearch(settings.exa_api_key, PINS))
    result = extract_all(
        found.sources,
        TOPIC,
        client,
        prompt=LangfusePromptSource(client.langfuse).get(EXTRACT_FOR_QUESTION_PROMPT),
        question=TOPIC,  # the topic is a question, so it is the question the brief answers
    )
    client.flush()

    by_source = {source.id: source for source in found.sources}
    for source in found.sources:
        count = sum(1 for c in result.claims if c.source_id == source.id)
        print(f"{source.id} | {source.publisher} | claims={count}")
    for dropped in result.dropped:
        print(f"dropped {dropped.source_id}: {dropped.error_detail}")

    for source in found.sources[:2]:
        print(f"\n--- {source.id} {source.publisher}")
        for c in result.claims:
            if c.source_id == source.id:
                print(f"{c.id} hedged={c.hedged}\n  text:  {c.text}\n  quote: {c.quote}")

    verbatim = sum(1 for c in result.claims if c.quote in by_source[c.source_id].text)
    print(
        f"\nnaive verbatim: {verbatim} in source, "
        f"{len(result.claims) - verbatim} not (of {len(result.claims)})"
    )
    assert result.claims
