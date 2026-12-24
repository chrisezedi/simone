"""What every stage of one research run shares: the services it uses, the prompts it fetched and
the facts about the run itself (which brief, which topic, when it started)."""

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime

from agents.research.evals.judges.factual_accuracy import JUDGE_TRUE_PROMPT
from agents.research.pipeline.gate import GateFactory, GateJudges
from agents.research.pipeline.llm_protocol import StructuredLLM
from agents.research.pipeline.search_stage import SearchProvider
from core.config import JUDGE_TRUE_PROMPT_VERSION
from core.db.briefs_repo import Origin, Pins, TopicType
from core.db.connection import SessionFactory
from core.prompt_store import (
    CHOOSE_ANGLE_PROMPT,
    CHOOSE_MAIN_ANSWER_PROMPT,
    CROSS_CHECK_PROMPT,
    ENRICHING_QUERIES_PROMPT,
    EXTRACT_FOR_MAIN_ANSWER_PROMPT,
    EXTRACT_FOR_QUESTION_PROMPT,
    PLAN_ANGLE_PROMPT,
    REFLECT_PROMPT,
    REVISE_FOR_MAIN_ANSWER_PROMPT,
    TARGET_QUERIES_PROMPT,
    FetchedPrompt,
    PromptSource,
)
from core.tracing import JsonValue, NoopTracer, RunSpan, Tracer


@dataclass(frozen=True)
class PipelineDeps:
    llm: StructuredLLM
    search: SearchProvider
    sessions: SessionFactory
    clock: Callable[[], datetime]
    pins: Pins
    prompts: PromptSource  # Langfuse prompt management; no local fallback
    gate: GateFactory  # the judges an API brief's gate runs, given the fetched judge prompt
    tracer: Tracer = field(default_factory=NoopTracer)
    # The final save is retried once after a database blip, this long after the failure.
    retry_delay: float = 1.0
    sleep: Callable[[float], None] = time.sleep


def prompt_metadata(prompt: FetchedPrompt) -> dict[str, JsonValue]:
    return {"prompt": prompt.name, "prompt_version": prompt.version}


@dataclass(frozen=True)
class RunPrompts:
    """Every prompt a run uses, fetched before any paid call (a prompt that can't be fetched
    ends the run with ``PromptUnavailableError``)."""

    plan_angle: FetchedPrompt
    choose_angle: FetchedPrompt
    target_queries: FetchedPrompt
    extract: FetchedPrompt
    choose_main_answer: FetchedPrompt
    enriching_queries: FetchedPrompt
    extract_for_main_answer: FetchedPrompt
    cross_check: FetchedPrompt
    reflect: FetchedPrompt
    revise: FetchedPrompt
    judge: FetchedPrompt | None  # only API briefs are judged


def fetch_run_prompts(deps: PipelineDeps, origin: Origin | None) -> RunPrompts:
    return RunPrompts(
        plan_angle=deps.prompts.get(PLAN_ANGLE_PROMPT),
        choose_angle=deps.prompts.get(CHOOSE_ANGLE_PROMPT),
        target_queries=deps.prompts.get(TARGET_QUERIES_PROMPT),
        extract=deps.prompts.get(EXTRACT_FOR_QUESTION_PROMPT),
        choose_main_answer=deps.prompts.get(CHOOSE_MAIN_ANSWER_PROMPT),
        enriching_queries=deps.prompts.get(ENRICHING_QUERIES_PROMPT),
        extract_for_main_answer=deps.prompts.get(EXTRACT_FOR_MAIN_ANSWER_PROMPT),
        cross_check=deps.prompts.get(CROSS_CHECK_PROMPT),
        reflect=deps.prompts.get(REFLECT_PROMPT),
        revise=deps.prompts.get(REVISE_FOR_MAIN_ANSWER_PROMPT),
        # The gate's judge prompt, by the version locked in code (ADR 0012), never by label.
        judge=(
            deps.prompts.get_version(JUDGE_TRUE_PROMPT, JUDGE_TRUE_PROMPT_VERSION)
            if origin == "api"
            else None
        ),
    )


@dataclass(frozen=True)
class RunContext:
    """What every stage after planning needs."""

    brief_id: str
    topic: str
    deps: PipelineDeps
    run: RunSpan
    trace_id: str | None
    prompts: RunPrompts
    started_at: datetime  # the one clock read: "today" for every stage and researched_at
    topic_type: TopicType
    # The main answer's check and the final gate use the same judges; None on an experiment.
    judges: GateJudges | None

    @property
    def today(self) -> date:
        return self.started_at.date()
