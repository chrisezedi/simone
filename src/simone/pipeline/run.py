"""Pipeline entry points: Plan, Search, Extract, Verify, Synthesize, Validate, Save."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from simone.config import PINS
from simone.db.briefs_repo import Pins, VerdictRow, complete_brief, finish_brief, set_topic_type
from simone.db.connection import SessionFactory
from simone.llm.errors import LLMCallError
from simone.pipeline.extract import AllSourcesFailedError, extract_all
from simone.pipeline.llm_protocol import StructuredLLM
from simone.pipeline.plan import plan
from simone.pipeline.quotes import verify_all
from simone.pipeline.search_stage import SearchProvider, run_search
from simone.pipeline.synthesize import SynthesisError, synthesize
from simone.pipeline.validate import ValidationResult, validate_brief
from simone.rulebook import RULEBOOK_VERSION
from simone.search.exa_search import SearchError

logger = logging.getLogger(__name__)

MIN_VERIFIED_CLAIMS = 8

# (brief_id, topic) -> None. Implementations never raise.
PipelineRunner = Callable[[str, str], None]


def run_stub_pipeline(session_factory: SessionFactory) -> PipelineRunner:
    """Build a runner that finishes the brief as ``error: pipeline not implemented``."""

    def run(brief_id: str, topic: str) -> None:
        del topic
        try:
            with session_factory() as session:
                finish_brief(
                    session,
                    brief_id,
                    status="error",
                    passed=None,
                    brief=None,
                    error_detail="pipeline not implemented",
                    rulebook_version=None,
                    pins=PINS,
                )
        except Exception:
            logger.exception("stub pipeline failed for %s", brief_id)

    return run


@dataclass(frozen=True)
class PipelineDeps:
    llm: StructuredLLM
    search: SearchProvider
    sessions: SessionFactory
    clock: Callable[[], datetime]
    pins: Pins


def _finish(
    deps: PipelineDeps,
    brief_id: str,
    status: Literal["insufficient", "error"],
    error_detail: str,
) -> bool:
    with deps.sessions() as session:
        return finish_brief(
            session,
            brief_id,
            status=status,
            passed=None,
            brief=None,
            error_detail=error_detail,
            rulebook_version=None,
            pins=deps.pins,
        )


def _verdict_rows(result: ValidationResult) -> list[VerdictRow]:
    m1 = VerdictRow(
        criterion="M1",
        source="code",
        claim_id=None,
        verdict="pass" if result.m1_passed else "fail",
        reason="; ".join(result.problems) or None,
        rulebook_version=RULEBOOK_VERSION,
    )
    m3 = [
        VerdictRow(
            criterion="M3",
            source="code",
            claim_id=v.claim_id,
            verdict="pass" if v.passed else "fail",
            reason=v.reason,
            rulebook_version=RULEBOOK_VERSION,
        )
        for v in result.m3
    ]
    return [m1, *m3]


def _run_stages(brief_id: str, topic: str, deps: PipelineDeps) -> None:
    planned = plan(topic, deps.llm, today=deps.clock().date())
    with deps.sessions() as session:
        if not set_topic_type(session, brief_id, planned.topic_type):
            return  # the brief is no longer running: stop quietly
    found = run_search(planned.queries, deps.search)
    if not found.sources:
        _finish(deps, brief_id, "insufficient", "no usable sources")
        return
    extracted = extract_all(found.sources, topic, deps.llm)
    verified = verify_all(extracted.claims, found.sources)
    for drop in verified.dropped:
        logger.info(
            "run %s dropped %s (%s, %s): %r",
            brief_id,
            drop.id,
            drop.source_id,
            drop.reason,
            drop.quote,
        )
    if len(verified.claims) < MIN_VERIFIED_CLAIMS:
        _finish(
            deps,
            brief_id,
            "insufficient",
            f"{len(verified.claims)} verified claims (needs {MIN_VERIFIED_CLAIMS})",
        )
        return
    brief = synthesize(
        topic, planned.topic_type, deps.clock(), verified.claims, found.sources, deps.llm
    )
    result = validate_brief(brief, verified=verified.claims, sources=found.sources)
    # Feature-1 temporary scope: passed is the code verdicts only (the judge arrives in feature 3).
    passed = result.m1_passed and all(v.passed for v in result.m3)
    with deps.sessions() as session:
        # False means the brief is no longer running: stop quietly.
        complete_brief(
            session,
            brief_id,
            brief=brief,
            passed=passed,
            verdicts=_verdict_rows(result),
            rulebook_version=RULEBOOK_VERSION,
            pins=deps.pins,
        )


def run_pipeline(brief_id: str, topic: str, deps: PipelineDeps) -> None:
    """Run one brief to a final status. Never raises."""
    try:
        _run_stages(brief_id, topic, deps)
    except (LLMCallError, SearchError, AllSourcesFailedError, SynthesisError) as error:
        _finish_safely(deps, brief_id, error.error_detail())
    except Exception as error:
        logger.exception("pipeline run %s crashed", brief_id)
        _finish_safely(deps, brief_id, f"internal: {type(error).__name__}")


def _finish_safely(deps: PipelineDeps, brief_id: str, error_detail: str) -> None:
    try:
        _finish(deps, brief_id, "error", error_detail)
    except Exception:
        logger.exception("could not record the failure of pipeline run %s", brief_id)


def make_runner(deps: PipelineDeps) -> PipelineRunner:
    def run(brief_id: str, topic: str) -> None:
        run_pipeline(brief_id, topic, deps)

    return run
