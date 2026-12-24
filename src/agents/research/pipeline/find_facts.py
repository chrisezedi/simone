"""Finding facts: the stages from writing searches to widening quotes, traced and saved.

A run does this twice. The first research is for its question (``find_facts_for_question``):
searches aimed at it, the pages they find (saved as read), the facts on each page, and each fact's
quote widened to its whole sentence. A first research that comes up short returns a
``ResearchShortfall`` instead of facts.

The second research is guided by the leading answer (``add_facts_for_leading_answer``): the same
stages, aimed at what makes that answer rich and at a better answer if there is one. It adds to the
first research's facts and pages and never replaces them, so finding nothing new is not a shortfall.
The main answer is chosen after it, from the facts of both.
"""

import logging
from collections.abc import Callable, Collection, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace

from agents.research.pipeline.angle import AngleQuestion, ShortfallKind
from agents.research.pipeline.extract import (
    AllSourcesFailedError,
    DroppedSource,
    IdentifiedCandidate,
    extract_all,
)
from agents.research.pipeline.quotes import widen_all
from agents.research.pipeline.run_context import RunContext, prompt_metadata
from agents.research.pipeline.search_stage import SearchStageResult, SourceDoc, run_search
from agents.research.pipeline.target_queries import (
    write_enriching_queries,
    write_target_queries,
)
from core.costs import add_cost
from core.db.briefs_repo import SourcePage, VerdictRow, add_source_pages, save_source_pages
from core.prompt_store import FetchedPrompt
from core.tracing import JsonValue, Score, Span, excerpt

logger = logging.getLogger(__name__)

MIN_CLAIMS = 8
# The ``insufficient`` detail when the targeted searches found no usable page, or every page's
# extract call failed (then followed by "; N sources failed: <reasons>"). ``core.api.card`` turns
# it into the card's words.
NO_USABLE_SOURCES = "no usable sources"
# The first research's first stage: its name on the first angle, and on Simone's second angle (board
# step 2, so the card goes back to "Searching sources").
TARGET_QUERIES_STAGE = "target-queries"
SECOND_ANGLE_TARGET_QUERIES_STAGE = "second-target-queries"


@dataclass(frozen=True)
class ResearchShortfall:
    """An angle whose research came up short: no usable sources (none found, or every page's
    extract call failed), or too few facts after extraction or cross-checking. On Simone's first
    angle it leads to a second angle; otherwise the run ends ``insufficient`` with
    ``error_detail``, its ``verdicts`` are saved and the ``scores`` are reported after that."""

    question: AngleQuestion  # as the brief has it now: sharpened, if a main answer was checked
    kind: ShortfallKind
    error_detail: str
    scores: list[Score] = field(default_factory=list)
    # The main answer's own rows, when one was checked before the angle came up short.
    verdicts: list[VerdictRow] = field(default_factory=list)


@dataclass(frozen=True)
class FoundFacts:
    """The facts found, the pages they came from, and the pages whose extract call failed."""

    facts: list[IdentifiedCandidate]
    sources: list[SourceDoc]
    dropped: list[DroppedSource]


def leave_out_facts(found: FoundFacts, fact_ids: Collection[str]) -> FoundFacts:
    """``found`` without the facts in ``fact_ids``; the others keep their ids."""
    return replace(found, facts=[fact for fact in found.facts if fact.id not in fact_ids])


def sources_output(found: SearchStageResult) -> JsonValue:
    """A search stage's output on the trace: each page's details, never its text."""
    return {
        "sources": [
            {"id": s.id, "url": s.url, "title": s.title, "publisher": s.publisher}
            for s in found.sources
        ],
        "cost_dollars": found.cost_dollars,
    }


def dropped_sources_note(dropped: Sequence[DroppedSource]) -> str:
    """``; N sources failed: <reasons>`` for the insufficient detail; empty when none failed."""
    if not dropped:
        return ""
    reasons = ", ".join(dict.fromkeys(d.error_detail for d in dropped))
    return f"; {len(dropped)} sources failed: {reasons}"


def find_facts_for_question(
    question: AngleQuestion, ctx: RunContext, *, target_queries_stage: str = TARGET_QUERIES_STAGE
) -> FoundFacts | ResearchShortfall:
    """The first research: searches aimed at ``question``, their pages, and the facts on them.

    ``target_queries_stage`` names the first stage: a second angle's has its own name, so the
    board shows it as step 2. The later stages keep their names. A second angle's pages replace
    the first angle's, with fresh source and claim ids.
    """
    queries = _write_target_queries(question, ctx, target_queries_stage)
    found = _search(queries, ctx, stage="search-sources", already_read=[])
    # The page text exactly as read, for the M2 eval to check quotes against (never re-fetched).
    with ctx.deps.sessions() as session:
        save_source_pages(session, ctx.brief_id, _pages_to_save(found.sources))
    if not found.sources:
        return ResearchShortfall(question, "no_usable_sources", NO_USABLE_SOURCES)
    try:
        extracted = extract_all(
            found.sources,
            ctx.topic,
            ctx.deps.llm,
            prompt=ctx.prompts.extract,
            question=question.text,
            observe=_observe_extract("extract-claims", ctx.prompts.extract, ctx),
        )
    except AllSourcesFailedError as every_page_failed:
        # Every page's extract call failed: the research found no usable sources (spec), which a
        # second angle may fix. A credits or auth error is re-raised as itself and stays an error.
        detail = NO_USABLE_SOURCES + dropped_sources_note(every_page_failed.dropped)
        return ResearchShortfall(question, "no_usable_sources", detail)
    facts = _widen_quotes(extracted.claims, found.sources, ctx, stage="widen-quotes")
    if len(facts) < MIN_CLAIMS:
        detail = f"{len(facts)} claims extracted (needs {MIN_CLAIMS})"
        detail += dropped_sources_note(extracted.dropped)
        return ResearchShortfall(question, "too_few_facts", detail)
    return FoundFacts(facts, found.sources, extracted.dropped)


def add_facts_for_leading_answer(
    question: AngleQuestion,
    leading_answer_sentence: str,
    first_research: FoundFacts,
    ctx: RunContext,
) -> FoundFacts:
    """The second research: the first research's facts and pages, then the new ones found with the
    leading answer as a guide. ``question`` is the one that was asked: it is only sharpened later,
    to fit the main answer.

    Pages already read are skipped, and source and claim numbers carry on, so no id means two
    things. New facts are numbered by counting ``first_research``'s, so it must still have every
    fact it found.

    When it finds no usable page or no fact, the first research stands as it is.
    """
    queries = _write_enriching_queries(question, leading_answer_sentence, ctx)
    found = _search(
        queries, ctx, stage="search-enriching-sources", already_read=first_research.sources
    )
    if not found.sources:
        return first_research
    with ctx.deps.sessions() as session:
        add_source_pages(session, ctx.brief_id, _pages_to_save(found.sources))
    prompt = ctx.prompts.extract_for_main_answer
    try:
        extracted = extract_all(
            found.sources,
            ctx.topic,
            ctx.deps.llm,
            prompt=prompt,
            question=question.text,
            leading_answer_sentence=leading_answer_sentence,
            first_claim_number=len(first_research.facts) + 1,
            observe=_observe_extract("extract-enriching-claims", prompt, ctx),
        )
    except AllSourcesFailedError as every_page_failed:
        # Not a reason to lose the first research. A credits or auth error is raised as itself.
        return replace(
            first_research, dropped=[*first_research.dropped, *every_page_failed.dropped]
        )
    new_facts = extracted.claims
    if new_facts:
        new_facts = _widen_quotes(new_facts, found.sources, ctx, stage="widen-enriching-quotes")
    return FoundFacts(
        facts=[*first_research.facts, *new_facts],
        sources=[*first_research.sources, *found.sources],
        dropped=[*first_research.dropped, *extracted.dropped],
    )


def _write_target_queries(question: AngleQuestion, ctx: RunContext, stage: str) -> list[str]:
    with ctx.run.stage(
        stage,
        "chain",
        input={"question": question.text, "today": ctx.today.isoformat()},
        metadata=prompt_metadata(ctx.prompts.target_queries),
    ) as span:
        queries = write_target_queries(
            question.text,
            topic=ctx.topic,
            today=ctx.today,
            llm=ctx.deps.llm,
            prompt=ctx.prompts.target_queries,
        )
        span.set_output({"queries": queries})
    return queries


def _write_enriching_queries(
    question: AngleQuestion, leading_answer_sentence: str, ctx: RunContext
) -> list[str]:
    with ctx.run.stage(
        "enriching-queries",
        "chain",
        input={
            "question": question.text,
            "main_answer": leading_answer_sentence,
            "today": ctx.today.isoformat(),
        },
        metadata=prompt_metadata(ctx.prompts.enriching_queries),
    ) as span:
        queries = write_enriching_queries(
            question.text,
            leading_answer_sentence,
            topic=ctx.topic,
            today=ctx.today,
            llm=ctx.deps.llm,
            prompt=ctx.prompts.enriching_queries,
        )
        span.set_output({"queries": queries})
    return queries


def _search(
    queries: list[str], ctx: RunContext, *, stage: str, already_read: Sequence[SourceDoc]
) -> SearchStageResult:
    """Run the searches. Pages ``already_read`` are skipped, and the new ones are numbered after
    them."""
    with ctx.run.stage(stage, "retriever", input={"queries": queries}) as span:
        found = run_search(
            queries,
            ctx.deps.search,
            first_source_number=len(already_read) + 1,
            already_read=already_read,
        )
        span.set_output(sources_output(found))
        span.set_metadata(
            {
                "provider": "exa",
                "query_count": len(queries),
                "source_count": len(found.sources),
                "excerpts": {source.id: excerpt(source.text) for source in found.sources},
            }
        )
    add_cost("exa", found.cost_dollars)
    return found


def _pages_to_save(sources: Sequence[SourceDoc]) -> list[SourcePage]:
    return [SourcePage(source.id, source.url, source.text) for source in sources]


def _observe_extract(
    stage: str, prompt: FetchedPrompt, ctx: RunContext
) -> Callable[[SourceDoc], AbstractContextManager[Span]]:
    """Opens one ``stage`` observation around each page's extract call."""

    def open_for(source: SourceDoc) -> AbstractContextManager[Span]:
        return ctx.run.stage(
            stage,
            "chain",
            input={"source_id": source.id, "excerpt": excerpt(source.text)},
            metadata=prompt_metadata(prompt),
        )

    return open_for


def _widen_quotes(
    facts: list[IdentifiedCandidate], sources: list[SourceDoc], ctx: RunContext, *, stage: str
) -> list[IdentifiedCandidate]:
    """Each fact with its quote widened to its whole sentence (no fact is ever dropped)."""
    with ctx.run.stage(
        stage,
        "chain",
        input={
            "claim_ids": [fact.id for fact in facts],
            "source_ids": [source.id for source in sources],
        },
    ) as span:
        widened = widen_all(facts, sources)
        span.set_output({"claims": len(widened.claims), "widened": widened.widened})
    logger.info(
        "run %s widened %d quotes to whole sentences: %s",
        ctx.brief_id,
        len(widened.widened),
        widened.widened,
    )
    return widened.claims
