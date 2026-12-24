"""One real run with Langfuse tracing on, then read the trace back and print its tree.

Used for the self-audit loop (brief Task 11): run, fetch, audit against the best-practices page.
Costs roughly $0.15.

Run: SIMONE_LIVE=1 uv run pytest tests/live/test_tracing_live.py -v -s
"""

import json
import time
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa
from langfuse.api.core.api_error import ApiError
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
from core.tracing import LangfuseTracer
from scripts.live._common import JSONValue, to_json

TOPIC = "why we procrastinate"
FIELDS = "core,basic,time,io,metadata,model,usage,metrics,trace_context"
POLL_SECONDS = 120
POLL_INTERVAL = 5


def short(value: JSONValue, limit: int = 160) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text if len(text) <= limit else f"{text[:limit]}... [{len(text)} chars]"


@pytest.mark.live
def test_traced_run_is_readable_back(
    session: Session, migrated_engine: sa.Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Test traces get their own environment so they never mix into production dashboards. Set
    # before LLMClient creates the Langfuse client, which reads it (scores use the same value).
    monkeypatch.setenv("LANGFUSE_TRACING_ENVIRONMENT", "test")
    settings = load_settings_from_env()
    client = LLMClient(settings, PINS)
    deps = PipelineDeps(
        llm=client,
        search=ExaSearch(settings.exa_api_key, PINS),
        sessions=session_factory(migrated_engine),
        clock=lambda: datetime.now(UTC),
        pins=PINS,
        prompts=LangfusePromptSource(client.langfuse),
        gate=build_gate_factory(settings, client),
        tracer=LangfuseTracer(client.langfuse),
    )
    brief_id = create_running_brief(session, topic=TOPIC, origin="experiment", forced=False)
    run_pipeline(brief_id, TOPIC, deps)
    client.flush()

    record = get_brief(session, brief_id)
    assert record is not None
    print(f"\nSTATUS: {record.status}  PASSED: {record.passed}  ERROR: {record.error_detail}")
    trace_id = session.execute(
        sa.text("SELECT langfuse_trace_id FROM briefs WHERE id = :id"), {"id": brief_id}
    ).scalar_one()
    assert isinstance(trace_id, str)
    url = client.langfuse.get_trace_url(trace_id=trace_id)
    print(f"BRIEF: {brief_id}\nTRACE: {trace_id}\nURL: {url}")
    expected_scores = len(record.verdicts)

    observations, scores = wait_for_trace_to_be_readable(client, trace_id, expected_scores)
    print_observation_tree(observations)
    print_trace_summary(observations, scores)
    assert record.status == "complete"
    assert any(o.get("name") == "simone-research-brief" for o in observations)
    assert len(scores) >= expected_scores


def trace_is_complete(
    observations: list[dict[str, JSONValue]],
    scores: list[dict[str, JSONValue]],
    expected_scores: int,
) -> bool:
    """True once Langfuse shows every step of the run, a model on each generation, and the
    scores."""
    names = [o.get("name") for o in observations]
    generations = [o for o in observations if o.get("type") == "GENERATION"]
    return (
        "simone-research-brief" in names
        and "validate-brief" in names
        and names.count("extract-claims") == names.count("extract")
        and "synthesize" in names
        and all(g.get("model") for g in generations)
        and len(scores) >= expected_scores
    )


def wait_for_trace_to_be_readable(
    client: LLMClient, trace_id: str, expected_scores: int
) -> tuple[list[dict[str, JSONValue]], list[dict[str, JSONValue]]]:
    """Poll Langfuse (it takes a while to show a trace) until the trace is complete or the time
    is up; return what was found."""
    observations: list[dict[str, JSONValue]] = []
    scores: list[dict[str, JSONValue]] = []
    deadline = time.monotonic() + POLL_SECONDS
    while True:
        try:
            result = client.langfuse.api.observations.get_many(
                trace_id=trace_id, fields=FIELDS, limit=100
            )
            observations = [
                item for item in (to_json(o) for o in result.data) if isinstance(item, dict)
            ]
            found = client.langfuse.api.scores.get_many(
                trace_id=trace_id, limit=100, fields="details,subject,annotation"
            )
            scores = [item for item in (to_json(s) for s in found.data) if isinstance(item, dict)]
        except ApiError as error:
            print(f"poll error: {error.status_code}")
        if trace_is_complete(observations, scores, expected_scores):
            break
        if time.monotonic() >= deadline:
            break
        time.sleep(POLL_INTERVAL)
    return observations, scores


def print_observation_tree(observations: list[dict[str, JSONValue]]) -> None:
    """Print each observation under its parent, indented, with its input, output and cost."""
    keys = sorted(observations[0]) if observations else []
    print(f"\nOBSERVATIONS ({len(observations)}); keys: {keys}")
    children: dict[str | None, list[dict[str, JSONValue]]] = {}
    for obs in observations:
        parent = obs.get("parentObservationId")
        children.setdefault(parent if isinstance(parent, str) else None, []).append(obs)

    def show(parent: str | None, depth: int) -> None:
        for obs in sorted(children.get(parent, []), key=lambda o: str(o.get("startTime"))):
            has_in = obs.get("input") not in (None, "")
            has_out = obs.get("output") not in (None, "")
            line = (
                f"{'  ' * depth}- {obs.get('type')} {obs.get('name')} "
                f"[in={has_in} out={has_out} level={obs.get('level')}]"
            )
            if obs.get("type") == "GENERATION":
                line += f" input_len={len(json.dumps(obs.get('input')))}"
                line += (
                    f" model={obs.get('model')} usage={obs.get('usageDetails')} "
                    f"cost={obs.get('totalCost')}"
                )
            print(line)
            print(f"{'  ' * depth}    input: {short(obs.get('input'))}")
            print(f"{'  ' * depth}    output: {short(obs.get('output'))}")
            if obs.get("metadata"):
                print(f"{'  ' * depth}    metadata: {short(obs.get('metadata'))}")
            obs_id = obs.get("id")
            if isinstance(obs_id, str):
                show(obs_id, depth + 1)

    show(None, 0)


def print_trace_summary(
    observations: list[dict[str, JSONValue]], scores: list[dict[str, JSONValue]]
) -> None:
    """Print the trace's root (name, tags, environment, input, output) and every score."""
    [root] = [o for o in observations if o.get("isRootObservation") is True]
    print(
        f"\nTRACE: name={root.get('traceName')} tags={root.get('tags')} "
        f"environment={root.get('environment')} root.metadata={short(root.get('metadata'), 400)}"
    )
    print(f"TRACE input (root): {short(root.get('input'))}")
    print(f"TRACE output (root): {short(root.get('output'))}")
    print(f"environments: {sorted({str(o.get('environment')) for o in observations})}")
    print(f"\nSCORES ({len(scores)})")
    for score in sorted(scores, key=lambda s: str(s.get("name"))):
        print(
            f"  {score.get('name')} = {score.get('value')} [{score.get('dataType')}] "
            f"comment={short(score.get('comment'), 80)} meta={score.get('metadata')}"
        )
