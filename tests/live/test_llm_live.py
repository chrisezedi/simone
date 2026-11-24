"""One tiny real call through LLMClient (OpenRouter + Langfuse). Costs well under $0.01.

Run: SIMONE_LIVE=1 uv run pytest tests/live -v -s
"""

import time

import pytest
from langfuse import get_client
from pydantic import BaseModel, Field

from simone.config import PINS, load_settings_from_env
from simone.llm.client import LLMClient

POLL_SECONDS = 45


class Fruits(BaseModel):
    label: str
    items: list[str] = Field(min_length=2, max_length=3)


@pytest.mark.live
def test_plan_call_is_validated_costed_and_traced() -> None:
    client = LLMClient(load_settings_from_env(), PINS)
    langfuse = get_client()
    with langfuse.start_as_current_observation(name="llm-live-smoke", as_type="span") as root:
        trace_id = root.trace_id
        result = client.structured_with_usage(
            "plan",
            system="Answer with the requested JSON only.",
            user="Give a one-word label and between 2 and 3 fruit names.",
            schema=Fruits,
        )
    client.flush()

    print(f"\nmodel={result.usage.model} cost_usd={result.usage.cost_usd} usage={result.usage}")
    print(f"trace_id={trace_id}")
    assert 2 <= len(result.value.items) <= 3
    assert result.usage.model == PINS.steps["plan"].model
    assert result.usage.cost_usd is not None and result.usage.cost_usd < 0.01

    deadline = time.monotonic() + POLL_SECONDS
    names: list[tuple[str | None, str | None]] = []
    while time.monotonic() < deadline:
        found = langfuse.api.observations.get_many(trace_id=trace_id, fields="core,basic", limit=10)
        names = [(str(o.type), o.name) for o in found.data]
        if ("GENERATION", "plan") in names:
            break
        time.sleep(3)
    print(f"observations={names}")
    assert ("GENERATION", "plan") in names
