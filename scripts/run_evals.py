"""Run the M2 (grounded) and M3 (true) evals over Simone's briefs and write the scores to Langfuse.

    uv run python -m scripts.run_evals <m2|m3|all> --sheet docs/labels/<file>.md [--briefs 1 15]
    uv run python -m scripts.run_evals <m2|m3|all> --experiment <experiment name>
    ... --dry-run                       print verdicts next to the human grades; write nothing
    ... --model anthropic/claude-opus-5.5   try another judge model for M3

Scores go on each fact's ``fact Cn`` step as ``judge-matches-quote`` (M2) and ``judge-true`` (M3),
next to the owner's ``human-*`` grades. Re-running replaces them. A fact whose eval fails after
its retries gets no score and is listed at the end (exit code 1). Exit code 2: a setup problem
(missing keys, the judge prompt can't be fetched, nothing to evaluate).
"""

import argparse
import contextvars
import sys
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from langfuse import Langfuse

from scripts.grades.sheet import SheetError, trace_order
from scripts.load_topics import langfuse_from_env
from simone.config import JUDGE_PINS, ConfigError, Settings, load_settings_from_env
from simone.costs import metered
from simone.db.briefs_repo import get_source_pages_for_trace
from simone.db.connection import SessionFactory, make_engine, session_factory
from simone.evals.judges.factual_accuracy import JUDGE_TRUE_PROMPT, TruthResult, judge_fact
from simone.evals.judges.grounding import GroundingResult, ground_claim
from simone.evals.judges.page_text import EXTRACT_STEP, page_texts
from simone.evals.langfuse_read import (
    ROOT_STEP,
    brief_of,
    fact_steps,
    root_step,
    scores,
    trace_steps,
)
from simone.evals.scores import GradeScore, categorical, ensure_configs, write_scores
from simone.llm.client import LLMClient
from simone.llm.errors import LLMCallError
from simone.pipeline.jev import JevClient, JevError
from simone.pipeline.prompt_store import (
    FetchedPrompt,
    LangfusePromptSource,
    PromptUnavailableError,
)
from simone.pipeline.schemas import Brief, Claim
from simone.search.exa_search import ExaSearch, SearchError

Which = Literal["m2", "m3", "all"]
M2_SCORE = "judge-matches-quote"
M3_SCORE = "judge-true"
HUMAN_OF = {M2_SCORE: "human-matches-quote", M3_SCORE: "human-true"}
EVAL_SCORES = [
    categorical(M2_SCORE, "M2 eval, per fact: at least half the quotes back the fact (Jev)."),
    categorical(M3_SCORE, "M3 eval, per fact: the fact is true by current best evidence (judge)."),
]
WORKERS = 6
EXPERIMENTS_SINCE = datetime(2026, 11, 1, tzinfo=UTC)


class SetupError(Exception):
    """Something is missing before any fact can be evaluated."""


@dataclass
class Tally:
    """Verdicts per eval, and agreement with the owner's grades where both are pass/fail."""

    verdicts: dict[str, dict[str, int]] = field(default_factory=dict)
    agree: dict[str, int] = field(default_factory=dict)
    compared: dict[str, int] = field(default_factory=dict)
    false_pass: dict[str, list[str]] = field(default_factory=dict)
    false_fail: dict[str, list[str]] = field(default_factory=dict)
    errored: list[str] = field(default_factory=list)

    def add(self, name: str, verdict: str, human: str | None, where: str) -> None:
        counts = self.verdicts.setdefault(name, {})
        counts[verdict] = counts.get(verdict, 0) + 1
        if human not in ("pass", "fail") or verdict not in ("pass", "fail"):
            return
        self.compared[name] = self.compared.get(name, 0) + 1
        if verdict == human:
            self.agree[name] = self.agree.get(name, 0) + 1
        elif verdict == "pass":
            self.false_pass.setdefault(name, []).append(where)
        else:
            self.false_fail.setdefault(name, []).append(where)

    def report(self) -> str:
        lines: list[str] = []
        for name, counts in self.verdicts.items():
            shown = ", ".join(f"{k} {v}" for k, v in sorted(counts.items()))
            lines.append(f"{name}: {shown}")
            compared = self.compared.get(name, 0)
            if compared:
                agree = self.agree.get(name, 0)
                lines.append(
                    f"  agrees with the human grade on {agree} of {compared} "
                    f"({agree / compared:.0%}; unsure on either side left out)"
                )
                for label, found in (
                    ("false passes", self.false_pass),
                    ("false fails", self.false_fail),
                ):
                    if found.get(name):
                        lines.append(f"  {label}: {', '.join(found[name])}")
        if self.errored:
            lines.append(f"errored (no score written): {', '.join(self.errored)}")
        return "\n".join(lines)


@dataclass(frozen=True)
class Evaluators:
    which: Which
    jev: JevClient | None
    judge: LLMClient | None
    search: ExaSearch | None
    prompt: FetchedPrompt | None
    saved_pages: Callable[[str], dict[str, str]]
    model: str | None  # the M3 judge's model


def _traces(lf: Langfuse, sheet: Path | None, experiment: str | None) -> list[str]:
    if sheet is not None:
        found = trace_order(sheet)
        if not found:
            raise SetupError(f"no trace ids in {sheet}")
        return found
    assert experiment is not None
    runs = [
        e
        for e in lf.api.experiments.list(from_start_time=EXPERIMENTS_SINCE, limit=100).data
        if e.name == experiment or e.name.startswith(f"{experiment} - ")
    ]
    if not runs:
        raise SetupError(f"no experiment named {experiment!r}")
    latest = max(runs, key=lambda e: e.start_time)
    traces: list[str] = []
    cursor: str | None = None
    while True:
        page = lf.api.experiments.list_items(
            from_start_time=EXPERIMENTS_SINCE, experiment_id=latest.id, limit=100, cursor=cursor
        )
        traces += [item.trace_id for item in page.data if item.trace_id not in traces]
        cursor = page.meta.cursor
        if not cursor or not page.data:
            return traces


def _setup(settings: Settings, lf: Langfuse, which: Which, model: str | None) -> Evaluators:
    jev = JevClient(settings.openrouter_api_key) if which in ("m2", "all") else None
    judge = search = prompt = None
    pins = JUDGE_PINS
    if which in ("m3", "all"):
        pins = JUDGE_PINS
        if model is not None:
            pin = pins.steps["judge_true"].model_copy(update={"model": model})
            pins = pins.model_copy(update={"steps": {"judge_true": pin}})
        judge = LLMClient(settings, pins, tracing_enabled=False)
        search = ExaSearch(settings.exa_api_key, pins)
        try:
            prompt = LangfusePromptSource(lf).get(JUDGE_TRUE_PROMPT)
        except PromptUnavailableError as error:
            raise SetupError(error.error_detail()) from None
    sessions: SessionFactory = session_factory(make_engine(settings.database_url))

    def saved(trace_id: str) -> dict[str, str]:
        with sessions() as session:
            return {k: p.text for k, p in get_source_pages_for_trace(session, trace_id).items()}

    model_used = pins.steps["judge_true"].model if which in ("m3", "all") else None
    return Evaluators(which, jev, judge, search, prompt, saved, model_used)


def _human_grades(lf: Langfuse, trace_id: str, step_ids: dict[str, str]) -> dict[str, str]:
    """``{claim_id}:{human score name}`` -> grade, from the fact steps' human scores."""
    claim_of = {step: claim for claim, step in step_ids.items()}
    found: dict[str, str] = {}
    for s in scores(lf, trace_id=trace_id):
        if s.name in HUMAN_OF.values() and s.subject and s.subject.id in claim_of:
            found[f"{claim_of[s.subject.id]}:{s.name}"] = str(s.value).lower()
    return found


@dataclass(frozen=True)
class _FactOutcome:
    claim: Claim
    grounding: GroundingResult | None = None
    truth: TruthResult | None = None
    error: str | None = None


def _evaluate_fact(
    ev: Evaluators, brief: Brief, pages: dict[str, str], claim: Claim
) -> _FactOutcome:
    try:
        grounding = ground_claim(claim, pages, ev.jev) if ev.jev is not None else None
        truth = None
        if ev.judge is not None and ev.search is not None and ev.prompt is not None:
            truth = judge_fact(
                claim.id, brief.topic, claim.text, search=ev.search, llm=ev.judge, prompt=ev.prompt
            )
    except JevError as error:
        return _FactOutcome(claim, error=error.error_detail())
    except SearchError as error:
        return _FactOutcome(claim, error=error.error_detail())
    except LLMCallError as error:
        return _FactOutcome(claim, error=error.error_detail())
    except Exception as error:  # reported against this fact; the other facts carry on
        return _FactOutcome(claim, error=f"internal: {type(error).__name__}: {error}")
    return _FactOutcome(claim, grounding, truth)


def evaluate_trace(
    lf: Langfuse,
    ev: Evaluators,
    trace_id: str,
    configs: dict[str, str],
    tally: Tally,
    *,
    dry_run: bool,
) -> None:
    steps = trace_steps(lf, trace_id, with_io=(ROOT_STEP, EXTRACT_STEP))
    root = root_step(steps)
    brief = brief_of(root)
    step_ids = fact_steps(steps, root)
    missing = [c.id for c in brief.claims if c.id not in step_ids]
    if missing:
        print(f"{trace_id}: skipped, no fact steps for {', '.join(missing)}", file=sys.stderr)
        tally.errored += [f"{trace_id[:8]}:{c}" for c in missing]
        return
    pages = page_texts(steps, lambda: ev.saved_pages(trace_id)) if ev.jev is not None else {}
    human = _human_grades(lf, trace_id, step_ids)
    publishers = {s.id: s.publisher for s in brief.sources}
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = [
            pool.submit(contextvars.copy_context().run, _evaluate_fact, ev, brief, pages, c)
            for c in brief.claims
        ]
        outcomes = [f.result() for f in futures]
    print(f"\n{brief.topic}  ({trace_id})")
    grades: list[GradeScore] = []
    for outcome in outcomes:
        cid = outcome.claim.id
        where = f"{trace_id[:8]}:{cid}"
        if outcome.error is not None:
            tally.errored.append(f"{where} ({outcome.error})")
            print(f"  {cid}: error: {outcome.error}")
            continue
        if outcome.grounding is not None:
            g = outcome.grounding
            tally.add(M2_SCORE, g.verdict, human.get(f"{cid}:{HUMAN_OF[M2_SCORE]}"), where)
            comment = g.comment(publishers)
            grades.append(
                GradeScore(
                    M2_SCORE,
                    g.verdict,
                    comment,
                    cid,
                    step_ids[cid],
                    metadata={
                        "quotes": [
                            {"source_id": q.source_id, "status": q.status, "noul": q.noul}
                            for q in g.quotes
                        ]
                    },
                )
            )
            print(
                f"  {cid} M2 {g.verdict:<6} (you: {human.get(f'{cid}:{HUMAN_OF[M2_SCORE]}', '-')}) "
                f"{comment.splitlines()[0]}"
            )
        if outcome.truth is not None and ev.prompt is not None and ev.judge is not None:
            t = outcome.truth
            tally.add(M3_SCORE, t.verdict, human.get(f"{cid}:{HUMAN_OF[M3_SCORE]}"), where)
            grades.append(
                GradeScore(
                    M3_SCORE,
                    t.verdict,
                    t.comment(),
                    cid,
                    step_ids[cid],
                    metadata={
                        "model": ev.model,
                        "prompt_version": ev.prompt.version,
                        "query": t.query,
                        "result_urls": list(t.result_urls),
                    },
                )
            )
            print(
                f"  {cid} M3 {t.verdict:<6} (you: {human.get(f'{cid}:{HUMAN_OF[M3_SCORE]}', '-')}) "
                f"{t.reason}"
            )
    if not dry_run and grades:
        write_scores(lf, trace_id, root.environment, grades, configs)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the M2 and M3 evals over Simone's briefs.")
    parser.add_argument("which", choices=["m2", "m3", "all"])
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--sheet", type=Path, help="grading file: which briefs, in which order")
    target.add_argument("--experiment", help="experiment name (its latest run is used)")
    parser.add_argument("--briefs", type=int, nargs="*", help="brief numbers from the sheet")
    parser.add_argument("--dry-run", action="store_true", help="print only; write no scores")
    parser.add_argument("--model", help="override the M3 judge model (OpenRouter id)")
    args = parser.parse_args(argv)
    try:
        settings = load_settings_from_env()
        lf = langfuse_from_env()
        traces = _traces(lf, args.sheet, args.experiment)
        if args.briefs:
            traces = [t for n, t in enumerate(traces, start=1) if n in args.briefs]
        ev = _setup(settings, lf, args.which, args.model)
        configs = {} if args.dry_run else ensure_configs(lf, EVAL_SCORES)
    except (ConfigError, SetupError, SheetError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    tally = Tally()
    with metered() as meter:
        for trace_id in traces:
            try:
                evaluate_trace(lf, ev, trace_id, configs, tally, dry_run=args.dry_run)
            except LookupError as error:
                tally.errored.append(f"{trace_id[:8]} ({error})")
                print(f"{trace_id}: {error}", file=sys.stderr)
    cost = meter.summary()
    print("\n" + tally.report())
    total = cost["total"]
    print(f"cost: ${total:.4f} " if total is not None else "cost: unknown ", end="")
    print("(" + ", ".join(f"{k} {v:.4f}" for k, v in cost.items() if k != "total" and v) + ")")
    if args.dry_run:
        print("dry run: no scores were written")
    return 1 if tally.errored else 0


if __name__ == "__main__":
    sys.exit(main())
