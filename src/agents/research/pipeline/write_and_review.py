"""Writing the brief: a first draft, then review and revise, and the pick of the best draft.

The reviewer (``reflect``) improves a brief but is not a gate: when it or a revision fails, the best
draft so far is kept. The main answer is locked, so the reviewer's problems with it or its facts are
set aside: they are on the trace, but never count, start a revision or keep one going.
"""

import logging
from dataclasses import dataclass, replace

from agents.research.pipeline.angle import AngleQuestion
from agents.research.pipeline.cross_check import CrossCheckResult
from agents.research.pipeline.main_answer import LockedMainAnswer
from agents.research.pipeline.reflect import (
    ReflectorProblem,
    reflect,
    set_aside_problems_with_locked_answer,
)
from agents.research.pipeline.run_context import RunContext, prompt_metadata
from agents.research.pipeline.schemas import Brief
from agents.research.pipeline.search_stage import SourceDoc
from agents.research.pipeline.synthesize import Revision, SynthesisError, synthesize
from agents.research.pipeline.validate import validate_brief
from core.llm.errors import LLMCallError
from core.tracing import JsonValue, Score

logger = logging.getLogger(__name__)

MIN_CLAIMS = 8
REFLECTION_ROUNDS_SCORE = "Reflection rounds"
SELECTED_DRAFT_SCORE = "Selected draft"
REFLECTOR_PROBLEMS_SCORE = "Reflector problems"
MAX_REVISIONS = 2
REFLECTOR_CRITERIA = ("M2", "M3", "M4", "M5")
REJECTING_CRITERIA = frozenset({"M2", "M3"})  # claim-level problems that remove the claim


@dataclass(frozen=True)
class BriefDraft:
    """One version of the brief, with what its checks found wrong with it."""

    number: int  # 1-based
    brief: Brief
    m1_problems: list[str]
    # The problems a revision can fix. None: its review failed or has not run.
    reflector_problems: list[ReflectorProblem] | None

    @property
    def problem_count(self) -> int:
        return len(self.reflector_problems or []) + len(self.m1_problems)

    @property
    def reviewed(self) -> bool:
        return self.reflector_problems is not None


def _select_best_draft(drafts: list[BriefDraft]) -> BriefDraft:
    """Rank drafts; the first of these that differs decides.

    1. A draft without a claim the reviewer rejected (M2 or M3, in any review) comes first, so
       the pick never restores a drifted or false claim.
    2. M1-clean drafts come before M1-broken ones, reviewed or not.
    3. A reviewed draft comes before one whose review failed.
    4. Fewest problems (an unreviewed draft counts its M1 problems), then the later draft.
    """
    rejected = {
        problem.target
        for draft in drafts
        for problem in draft.reflector_problems or []
        if problem.criterion in REJECTING_CRITERIA
    }

    def rank(draft: BriefDraft) -> tuple[bool, bool, bool, int, int]:
        has_rejected = any(claim.id in rejected for claim in draft.brief.claims)
        return (
            has_rejected,
            bool(draft.m1_problems),
            not draft.reviewed,
            draft.problem_count,
            -draft.number,
        )

    return min(drafts, key=rank)


def _problem_text(problem: ReflectorProblem) -> str:
    return f"{problem.criterion} {problem.target}: {problem.problem} Fix: {problem.fix}"


def reflection_scores(
    trace_id: str, review_count: int, best_draft: BriefDraft, draft_count: int
) -> list[Score]:
    scores = [
        Score(
            REFLECTION_ROUNDS_SCORE,
            float(review_count),
            "NUMERIC",
            None,
            {},
            f"{trace_id}-reflection-rounds",
        ),
        Score(
            SELECTED_DRAFT_SCORE,
            float(best_draft.number),
            "NUMERIC",
            f"draft {best_draft.number} of {draft_count}",
            {},
            f"{trace_id}-selected-draft",
        ),
    ]
    if best_draft.reviewed:  # no count for a draft the reflector never reviewed
        scores.append(
            Score(
                REFLECTOR_PROBLEMS_SCORE,
                float(len(best_draft.reflector_problems or [])),
                "NUMERIC",
                None,
                {},
                f"{trace_id}-reflector-problems",
            )
        )
    return scores


@dataclass(frozen=True)
class BestDraftAfterReview:
    """The draft the brief is made from, and how much reviewing it took to get there."""

    best_draft: BriefDraft
    review_count: int  # reflect calls made
    draft_count: int


@dataclass(frozen=True)
class _Writing:
    """What the first draft, the reviews and the revisions all work from."""

    question: AngleQuestion
    locked_answer: LockedMainAnswer
    cross: CrossCheckResult
    sources: list[SourceDoc]
    ctx: RunContext

    def write(self, cross: CrossCheckResult, feedback: Revision | None = None) -> Brief:
        """One draft from the facts in ``cross``; a revision when there is ``feedback``."""
        return synthesize(
            self.ctx.topic,
            self.ctx.topic_type,
            self.ctx.started_at,
            cross,
            self.sources,
            self.ctx.deps.llm,
            feedback=feedback,
            revise_prompt=None if feedback is None else self.ctx.prompts.revise,
            question=self.question,
            locked_answer=self.locked_answer,
        )

    def as_unreviewed_draft(self, number: int, brief: Brief) -> BriefDraft:
        format_check = validate_brief(
            brief, merged=self.cross.claims, origin_of=self.cross.origin_of
        )
        return BriefDraft(number, brief, format_check.problems, None)


def write_and_review_brief(
    question: AngleQuestion,
    locked_answer: LockedMainAnswer,
    ctx: RunContext,
    cross: CrossCheckResult,
    sources: list[SourceDoc],
) -> BestDraftAfterReview:
    """Write a first draft around ``locked_answer``, then review and revise it (at most
    ``MAX_REVISIONS`` times) and keep the best draft (``_select_best_draft``)."""
    writing = _Writing(question, locked_answer, cross, sources, ctx)
    drafts = [_write_first_draft(writing)]
    review_count = 0
    # Claims the reviewer rejected (wording drifts from the quote, or false) are never offered
    # to a later revision, so a revision cannot put them back (live finding, 2026-11-24). The
    # main answer's own facts are never among them: problems with those were set aside.
    rejected: set[str] = set()
    while True:
        review_count += 1
        reviewed = _review_draft(drafts[-1], writing)
        if reviewed is None:
            break
        drafts[-1] = reviewed
        if reviewed.problem_count == 0 or len(drafts) > MAX_REVISIONS:
            break
        rejected |= _rejected_claims(reviewed, cross)
        offered = replace(cross, claims=[c for c in cross.claims if c.id not in rejected])
        if len(offered.claims) < MIN_CLAIMS:
            logger.info("run %s: too few claims left to revise; keeping best draft", ctx.brief_id)
            break
        revised = _revise_draft(reviewed, offered, writing)
        if revised is None:
            break
        drafts.append(revised)
    best_draft = _select_best_draft(drafts)
    ctx.run.set_metadata(
        {
            "draft_problem_counts": [d.problem_count if d.reviewed else None for d in drafts],
            "selected_draft": best_draft.number,
        }
    )
    return BestDraftAfterReview(
        best_draft=best_draft, review_count=review_count, draft_count=len(drafts)
    )


def _write_first_draft(writing: _Writing) -> BriefDraft:
    ctx = writing.ctx
    with ctx.run.stage(
        "synthesize-brief",
        "chain",
        input={
            "topic": ctx.topic,
            "topic_type": ctx.topic_type,
            "main_answer": writing.locked_answer.text,
            "main_answer_claim_ids": list(writing.locked_answer.claim_ids),
            "merged_claim_ids": [claim.id for claim in writing.cross.claims],
        },
    ) as span:
        brief = writing.write(writing.cross)
        span.set_output(
            {
                "claims": len(brief.claims),
                "key_points": len(brief.key_points),
                "sources": len(brief.sources),
                "jobs": {claim.id: claim.job for claim in brief.claims},
            }
        )
    return writing.as_unreviewed_draft(1, brief)


def _rejected_claims(reviewed: BriefDraft, cross: CrossCheckResult) -> set[str]:
    targets = {
        problem.target
        for problem in reviewed.reflector_problems or []
        if problem.criterion in REJECTING_CRITERIA
    }
    return targets & {claim.id for claim in cross.claims}


def _problems_for_trace(problems: list[ReflectorProblem]) -> JsonValue:
    return [
        {"criterion": p.criterion, "target": p.target, "problem": p.problem, "fix": p.fix}
        for p in problems
    ]


def _review_draft(draft: BriefDraft, writing: _Writing) -> BriefDraft | None:
    """``draft`` with the problems a revision can fix, or ``None`` when the review failed."""
    ctx = writing.ctx
    with ctx.run.stage(
        "reflect-draft",
        "chain",
        input={"draft": draft.number},
        metadata=prompt_metadata(ctx.prompts.reflect),
    ) as span:
        try:
            found = reflect(
                draft.brief,
                sources=writing.sources,
                llm=ctx.deps.llm,
                prompt=ctx.prompts.reflect,
            )
        except LLMCallError as error:
            # Reflection improves a brief but is not a gate: keep the best draft so far.
            logger.warning("reflect failed for run %s: %s", ctx.brief_id, error.error_detail())
            span.mark_error(error.error_detail())
            return None
        fixable, set_aside = set_aside_problems_with_locked_answer(
            found, writing.locked_answer.claim_ids
        )
        reviewed = replace(draft, reflector_problems=fixable)
        by_criterion = {c: sum(1 for p in fixable if p.criterion == c) for c in REFLECTOR_CRITERIA}
        span.set_output(
            {**by_criterion, "M1": len(reviewed.m1_problems), "total": reviewed.problem_count}
        )
        span.set_metadata(
            {
                "problems": _problems_for_trace(fixable),
                "problems_with_locked_answer": _problems_for_trace(set_aside),
                "m1_problems": reviewed.m1_problems,
            }
        )
    return reviewed


def _revise_draft(
    reviewed: BriefDraft, offered: CrossCheckResult, writing: _Writing
) -> BriefDraft | None:
    """The next draft, written from the ``offered`` facts to fix the review's problems; ``None``
    when the revision failed."""
    ctx = writing.ctx
    feedback = Revision(
        draft=reviewed.brief,
        problems=[
            *(_problem_text(p) for p in reviewed.reflector_problems or []),
            *(f"M1 format check: {text}" for text in reviewed.m1_problems),
        ],
    )
    number = reviewed.number + 1
    with ctx.run.stage(
        "revise-draft",
        "chain",
        input={"draft": number},
        metadata=prompt_metadata(ctx.prompts.revise),
    ) as span:
        try:
            revised = writing.write(offered, feedback)
        except (LLMCallError, SynthesisError) as error:
            logger.warning("revise failed for run %s: %s", ctx.brief_id, error.error_detail())
            span.mark_error(error.error_detail())
            return None
        before = [claim.id for claim in reviewed.brief.claims]
        after = [claim.id for claim in revised.claims]
        span.set_output(
            {
                "added_claim_ids": [i for i in after if i not in before],
                "removed_claim_ids": [i for i in before if i not in after],
            }
        )
    return writing.as_unreviewed_draft(number, revised)
