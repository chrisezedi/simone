"""Real Plan -> Search -> Extract -> Verify -> Synthesize. Costs roughly $0.10.

Run: SIMONE_LIVE=1 uv run pytest tests/live/test_synthesize_live.py -v -s
"""

from datetime import UTC, datetime

import pytest

from agents.research.pipeline.angle import AngleQuestion
from agents.research.pipeline.cross_check import cross_check
from agents.research.pipeline.extract import extract_all
from agents.research.pipeline.main_answer import LockedMainAnswer
from agents.research.pipeline.plan import plan
from agents.research.pipeline.quotes import widen_all
from agents.research.pipeline.search_stage import run_search
from agents.research.pipeline.synthesize import synthesize
from agents.research.search.exa_search import ExaSearch
from core.config import PINS, load_settings_from_env
from core.llm.client import LLMClient
from core.prompt_store import (
    CROSS_CHECK_PROMPT,
    EXTRACT_FOR_QUESTION_PROMPT,
    PLAN_PROMPT,
    LangfusePromptSource,
)

TOPIC = "why we procrastinate"


@pytest.mark.live
def test_synthesize_on_a_real_topic() -> None:
    settings = load_settings_from_env()
    client = LLMClient(settings, PINS)
    now = datetime.now(UTC)
    planned = plan(
        TOPIC,
        client,
        today=now.date(),
        prompt=LangfusePromptSource(client.langfuse).get(PLAN_PROMPT),
    )
    found = run_search(planned.queries, ExaSearch(settings.exa_api_key, PINS))
    prompts = LangfusePromptSource(client.langfuse)
    # The topic is a question, so it is the question the brief answers.
    question = AngleQuestion(text=TOPIC, source="owner")
    extracted = extract_all(
        found.sources,
        TOPIC,
        client,
        prompt=prompts.get(EXTRACT_FOR_QUESTION_PROMPT),
        question=question.text,
    )
    widened = widen_all(extracted.claims, found.sources)
    print(f"widened {len(widened.widened)} of {len(widened.claims)} quotes")
    cross = cross_check(
        widened.claims, found.sources, TOPIC, client, prompt=prompts.get(CROSS_CHECK_PROMPT)
    )
    # A stand-in for the chosen main answer: one of the facts, word for word.
    stand_in = LockedMainAnswer(cross.claims[0].text, (cross.claims[0].id,), is_checked=False)
    brief = synthesize(
        TOPIC,
        planned.topic_type,
        now,
        cross,
        found.sources,
        client,
        question=question,
        locked_answer=stand_in,
    )
    client.flush()

    answer = brief.answer.text if brief.answer is not None else "(none)"
    print(f"\nANSWER: {answer}\nSUMMARY: {brief.summary.text}")
    for point in brief.key_points:
        print(f"{point.id}: {point.text}  {point.claim_ids}")
    for caveat in brief.caveats:
        print(f"CAVEAT: {caveat.text}  {caveat.claim_ids}")
    sources = {s.id: s for s in brief.sources}
    for claim in brief.claims:
        if claim.disputed:
            source = sources[claim.source_ids[0]]
            print(
                f"\nHEDGED {claim.id} (final text): {claim.text}\n"
                f"  publisher={source.publisher!r} author={source.author!r} title={source.title!r}"
            )
    assert 8 <= len(brief.claims) <= 15
