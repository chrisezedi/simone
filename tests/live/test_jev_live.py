"""One real Jev call through OpenRouter's Decisions API. Costs a fraction of a cent.

Run: SIMONE_LIVE=1 uv run pytest tests/live/test_jev_live.py -v -s
"""

import pytest

from agents.research.pipeline.jev import JevClient
from core.config import load_settings_from_env

CLAIM = (
    "In one trial, adults who drank two cups of green tea a day had lower LDL cholesterol after "
    "eight weeks than adults who drank water."
)
SUPPORTING = (
    "In the trial, adults who drank two cups of green tea a day had lower LDL cholesterol "
    "after eight weeks than those who drank water."
)
NOT_SUPPORTING = (
    "Green tea contains catechins, and some researchers think these may affect how the body "
    "handles fat, although this has only been tested in rats."
)


@pytest.mark.live
def test_jev_separates_a_supporting_from_a_non_supporting_passage() -> None:
    client = JevClient(load_settings_from_env().openrouter_api_key)
    supporting, not_supporting = client.support(CLAIM, [SUPPORTING, NOT_SUPPORTING])
    print(f"\nsupporting noul={supporting:.3f}, not supporting noul={not_supporting:.3f}")
    assert supporting > 0.7
    assert not_supporting < 0.3
