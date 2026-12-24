"""Real full pipeline through run_pipeline into the test database. Costs roughly $0.15.

Run: SIMONE_LIVE=1 uv run pytest tests/live/test_validate_live.py -v -s
"""

from datetime import UTC, datetime

import pytest
import sqlalchemy as sa
from sqlmodel import Session

from agents.research.pipeline.run import run_pipeline
from agents.research.pipeline.run_context import PipelineDeps
from agents.research.search.exa_search import ExaSearch
from core.api.app import build_gate_factory
from core.config import PINS, load_settings_from_env
from core.db.briefs_repo import create_running_brief, get_brief
from core.db.connection import session_factory
from core.llm.client import LLMClient
from core.prompt_store import LangfusePromptSource

TOPIC = "why we procrastinate"


@pytest.mark.live
def test_full_pipeline_validates_and_saves(session: Session, migrated_engine: sa.Engine) -> None:
    settings = load_settings_from_env()
    client = LLMClient(settings, PINS)
    factory = session_factory(migrated_engine)
    deps = PipelineDeps(
        llm=client,
        search=ExaSearch(settings.exa_api_key, PINS),
        sessions=factory,
        clock=lambda: datetime.now(UTC),
        pins=PINS,
        prompts=LangfusePromptSource(client.langfuse),
        gate=build_gate_factory(settings, client),
    )
    brief_id = create_running_brief(session, topic=TOPIC, origin="experiment", forced=False)
    run_pipeline(brief_id, TOPIC, deps)
    client.flush()

    record = get_brief(session, brief_id)
    assert record is not None
    print(f"\nSTATUS: {record.status}  PASSED: {record.passed}  ERROR: {record.error_detail}")
    print(f"RULEBOOK_VERSION: {record.rulebook_version}")
    m1 = [v for v in record.verdicts if v.criterion == "M1"]
    m3 = [v for v in record.verdicts if v.criterion == "M2"]
    for v in m1:
        print(f"M1: {v.verdict}  reason={v.reason!r}")
    print(
        f"M2: {sum(v.verdict == 'pass' for v in m3)} pass, "
        f"{sum(v.verdict == 'fail' for v in m3)} fail"
    )
    for v in m3:
        if v.verdict == "fail":
            print(f"  M2 fail {v.claim_id}: {v.reason}")
    if record.brief is not None:
        brief = record.brief
        print(
            f"claims={len(brief.claims)} key_points={len(brief.key_points)} "
            f"sources={len(brief.sources)}"
        )
        print(f"ANGLE: {brief.angle.text if brief.angle is not None else None}")
    assert record.status == "complete"
    assert len(m1) == 1
