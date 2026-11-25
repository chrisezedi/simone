"""Real Plan + Search + Extract + Verify. Costs about $0.05.

Run: SIMONE_LIVE=1 uv run pytest tests/live/test_quotes_live.py -v -s
"""

from collections import Counter
from datetime import date
from difflib import SequenceMatcher

import pytest

from simone.config import PINS, load_settings_from_env
from simone.llm.client import LLMClient
from simone.pipeline.extract import extract_all
from simone.pipeline.plan import plan
from simone.pipeline.prompt_store import EXTRACT_PROMPT, LangfusePromptSource
from simone.pipeline.quotes import normalise, verify_all
from simone.pipeline.search_stage import run_search
from simone.search.exa_search import ExaSearch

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
def test_plan_search_extract_verify_on_a_real_topic() -> None:
    settings = load_settings_from_env()
    client = LLMClient(settings, PINS)
    planned = plan(TOPIC, client, today=date.today())
    found = run_search(planned.queries, ExaSearch(settings.exa_api_key, PINS))
    extracted = extract_all(
        found.sources,
        TOPIC,
        client,
        prompt=LangfusePromptSource(client.langfuse).get(EXTRACT_PROMPT),
    )
    client.flush()
    verified = verify_all(extracted.claims, found.sources)

    by_source = {source.id: source for source in found.sources}
    reasons = Counter(d.reason for d in verified.dropped)
    print(
        f"\nextracted={len(extracted.claims)} verified={len(verified.claims)} "
        f"dropped={len(verified.dropped)} by_reason={dict(reasons)}"
    )
    for source_id, rate in verified.drop_rates.items():
        print(f"{source_id} {by_source[source_id].publisher} drop_rate={rate}")
    for drop in verified.dropped:
        print(f"\n--- {drop.id} {drop.source_id} {drop.reason}\n  quote:   {drop.quote!r}")
        if drop.reason == "not_found":
            ratio, window = closest_window(drop.quote, by_source[drop.source_id].text)
            print(f"  closest ({ratio:.2f}): {window!r}")
            print(f"  normalised quote:  {normalise(drop.quote)!r}")
    assert extracted.claims
