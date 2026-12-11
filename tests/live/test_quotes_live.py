"""Real Plan + Search + Extract, then a report of which quotes are found on their pages
(diagnostic only: Simone keeps every claim; the M2 eval judges quotes). Costs about $0.05.

Run: SIMONE_LIVE=1 uv run pytest tests/live/test_quotes_live.py -v -s
"""

from collections import Counter
from datetime import date
from difflib import SequenceMatcher

import pytest

from agents.research.pipeline.extract import extract_all
from agents.research.pipeline.plan import plan
from agents.research.pipeline.quotes import normalise, verify_quote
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


def closest_window(quote: str, source: str) -> tuple[float, str]:
    """Best-matching stretch of the normalised source, scanned in half-quote steps."""
    needle = normalise(quote)
    haystack = normalise(source)
    width = len(needle)
    step = max(1, width // 4)
    best = (0.0, "")
    for start in range(0, max(1, len(haystack) - width + 1), step):
        window = haystack[start : start + width]
        ratio = SequenceMatcher(None, needle, window, autojunk=False).ratio()
        if ratio > best[0]:
            best = (ratio, window)
    return best


@pytest.mark.live
def test_plan_search_extract_and_report_quotes_on_a_real_topic() -> None:
    settings = load_settings_from_env()
    client = LLMClient(settings, PINS)
    planned = plan(
        TOPIC,
        client,
        today=date.today(),
        prompt=LangfusePromptSource(client.langfuse).get(PLAN_PROMPT),
    )
    found = run_search(planned.queries, ExaSearch(settings.exa_api_key, PINS))
    extracted = extract_all(
        found.sources,
        TOPIC,
        client,
        prompt=LangfusePromptSource(client.langfuse).get(EXTRACT_FOR_QUESTION_PROMPT),
        question=TOPIC,  # the topic is a question, so it is the question the brief answers
    )
    client.flush()
    by_source = {source.id: source for source in found.sources}
    checks = [
        (c, verify_quote(c.quote, by_source[c.source_id].text))
        for c in extracted.claims
        if c.source_id in by_source
    ]
    reasons = Counter(check.reason for _, check in checks)
    print(f"\nextracted={len(extracted.claims)} by_reason={dict(reasons)}")
    for claim, check in checks:
        if check.ok:
            continue
        print(f"\n--- {claim.id} {claim.source_id} {check.reason}\n  quote:   {claim.quote!r}")
        if check.reason == "not_found":
            ratio, window = closest_window(claim.quote, by_source[claim.source_id].text)
            print(f"  closest ({ratio:.2f}): {window!r}")
            print(f"  normalised quote:  {normalise(claim.quote)!r}")
    assert extracted.claims
