"""Calibrate a judge: run it as a Langfuse experiment over its calibration dataset, marked against
the owner's grades.

    uv run python -m scripts.calibrate_judge factual-accuracy --split dev \
        --name judge-factual-accuracy-v1-sonnet
    uv run python -m scripts.calibrate_judge grounded --split dev --name judge-grounded-v1-jev
    uv run python -m scripts.calibrate_judge all --split dev --name first-baseline-judge-run
        (both judges, one after the other: first-baseline-judge-run-factual-accuracy and
        first-baseline-judge-run-grounded)
    ... --briefs 1 15     only the facts of these briefs (a quick trial)
    ... --model anthropic/claude-opus-5.5     try another model for the factual-accuracy judge
    ... --prompt-version 2     calibrate a candidate simone/judge-true version (default: the
        version locked in code, JUDGE_TRUE_PROMPT_VERSION: the same wording the gate runs)
    ... --repeat 3     judge repetitions: run it 3 times (<name>-run1, -run2, -run3), then report
        how often each fact's verdict changed between runs (the flip rate)

Each run is a named experiment on ``simone/judges/<judge>/<split>``. Every fact gets the judge's
``verdict`` and an ``agreement`` mark (agree, false_pass, false_fail, not_compared); the run gets
its totals. Compare runs in Langfuse (Datasets > the judge's dataset > Experiments > Compare).
With ``--repeat``, each run also gets a ``flip_rate`` score (the share of facts whose verdict was
not the same in every run). Every run also gets ``meets_thresholds`` (yes or no): the judge is
trusted only when agreement is at least ``JUDGE_MIN_AGREEMENT`` and, with ``--repeat``, the flip
rate at most ``JUDGE_MAX_FLIP_RATE``.
Exit codes: 0 done and trusted, 1 some facts errored (no verdict), 2 setup problem, 3 the judge
missed a reliability threshold (the runs are still saved).
"""

import argparse
import asyncio
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from langfuse import Evaluation, Langfuse
from langfuse.api import DatasetItem, NotFoundError
from langfuse.experiment import ExperimentItemResult, TaskFunction

from agents.research.evals.judges.calibrate import (
    Grade,
    ItemMark,
    JudgeOutput,
    consistency,
    factual_accuracy_task,
    grounded_task,
    mark,
    parse,
    run_metadata,
    threshold_check,
    totals,
    trust_problems,
)
from agents.research.evals.judges.calibration import FOLDERS, Judge, dataset_name
from agents.research.evals.judges.factual_accuracy import JUDGE_TRUE_PROMPT
from agents.research.pipeline.jev import JevClient, support_wording_id
from agents.research.search.exa_search import ExaSearch
from core.config import (
    JEV_MODEL,
    JUDGE_MAX_FLIP_RATE,
    JUDGE_MIN_AGREEMENT,
    JUDGE_PINS,
    JUDGE_TRUE_PROMPT_VERSION,
    ConfigError,
    load_settings_from_env,
)
from core.costs import metered
from core.llm.client import LLMClient
from core.prompt_store import (
    FetchedPrompt,
    LangfusePromptSource,
    PromptUnavailableError,
)
from scripts.load_topics import langfuse_from_env

JUDGE_BY_FOLDER: dict[str, Judge] = {folder: judge for judge, folder in FOLDERS.items()}
CONCURRENCY = 6
MAX_REPEAT = 10


class SetupError(Exception):
    """Something is missing before any fact can be judged."""


def _item_evaluator(
    *, input: object, output: object, expected_output: object, **kwargs: object
) -> list[Evaluation]:
    del input, kwargs
    m = mark(output, expected_output)
    return [
        Evaluation(name="verdict", value=m.verdict, data_type="CATEGORICAL", comment=m.comment),
        Evaluation(
            name="agreement",
            value=m.agreement,
            data_type="CATEGORICAL",
            comment=f"your grade: {m.expected}" + (f" ({m.note})" if m.note else ""),
        ),
    ]


def _marks(item_results: Sequence[ExperimentItemResult]) -> list[ItemMark]:
    found: list[ItemMark] = []
    for result in item_results:
        expected = result.item.expected_output if isinstance(result.item, DatasetItem) else None
        found.append(mark(result.output, expected))
    return found


def _run_evaluator(
    *, item_results: list[ExperimentItemResult], **kwargs: object
) -> list[Evaluation]:
    del kwargs
    t = totals(_marks(item_results))
    rate = t.agreement_rate
    return [
        Evaluation(
            name="agreement_rate",
            value=rate if rate is not None else 0.0,
            comment=f"{t.agreed} of {t.compared} where both said pass or fail",
        ),
        Evaluation(name="false_passes", value=t.false_pass, comment="passed what the owner failed"),
        Evaluation(name="false_fails", value=t.false_fail, comment="failed what the owner passed"),
        Evaluation(name="judge_unsure", value=t.judge_unsure),
        Evaluation(name="human_unsure", value=t.human_unsure),
    ]


def _task(run: Callable[[object], JudgeOutput]) -> TaskFunction:
    async def task(*, item: object, **kwargs: object) -> object:
        del kwargs
        item_input = item.input if isinstance(item, DatasetItem) else None
        output = await asyncio.to_thread(run, item_input)  # carries the cost meter's context
        return output.model_dump(mode="json")

    return task


class ExactVersionPromptSource(Protocol):
    """Fetches a prompt by its version number (``LangfusePromptSource`` does)."""

    def get_version(self, name: str, version: int) -> FetchedPrompt: ...


def fetch_judge_prompt(source: ExactVersionPromptSource, version: int) -> FetchedPrompt:
    """Exactly this ``simone/judge-true`` version (ADR 0012), never the ``production`` label."""
    try:
        return source.get_version(JUDGE_TRUE_PROMPT, version)
    except PromptUnavailableError as error:
        raise SetupError(error.error_detail()) from None


def _build_task(
    judge: Judge, lf: Langfuse, model: str | None, prompt_version: int
) -> tuple[TaskFunction, str]:
    settings = load_settings_from_env()
    if judge == "grounded":
        return _task(grounded_task(jev=JevClient(settings.openrouter_api_key))), str(
            run_metadata("grounded", JEV_MODEL, None, wording=support_wording_id())
        )
    pins = JUDGE_PINS
    if model is not None:
        pin = pins.steps["judge_true"].model_copy(update={"model": model})
        pins = pins.model_copy(update={"steps": {"judge_true": pin}})
    prompt = fetch_judge_prompt(LangfusePromptSource(lf), prompt_version)
    llm = LLMClient(settings, pins, tracing_enabled=False)
    run = factual_accuracy_task(
        search=ExaSearch(settings.exa_api_key, pins), llm=llm, prompt=prompt
    )
    used = pins.steps["judge_true"].model
    return _task(run), str(run_metadata("factual-accuracy", used, prompt))


@dataclass(frozen=True)
class RunOutcome:
    """What one finished run left behind, for comparing repeated runs."""

    code: int
    run_name: str
    experiment_id: str | None
    verdicts: dict[str, Grade]  # by dataset item id
    facts: dict[str, str]
    agreement_rate: float | None


def _fact_text(item: object) -> str:
    given = item.input if isinstance(item, DatasetItem) else None
    fact = given.get("fact") if isinstance(given, dict) else None
    return fact if isinstance(fact, str) else "?"


def run_one(
    judge: Judge,
    *,
    split: str,
    run_name: str,
    briefs: list[int] | None,
    model: str | None,
    prompt_version: int = JUDGE_TRUE_PROMPT_VERSION,
) -> RunOutcome | None:
    """Run one judge over its calibration dataset as the experiment ``run_name``; ``None`` when
    something is missing before any fact can be judged."""
    name = dataset_name(judge, split)
    try:
        lf = langfuse_from_env()
        try:
            dataset = lf.get_dataset(name)
        except NotFoundError:
            raise SetupError(
                f"no dataset {name}: build it with scripts.build_judge_datasets"
            ) from None
        task, described = _build_task(judge, lf, model, prompt_version)
    except (ConfigError, SetupError) as error:
        print(f"error: {error}", file=sys.stderr)
        return None
    items = [
        i
        for i in dataset.items
        if not briefs or (isinstance(i.metadata, dict) and i.metadata.get("brief") in briefs)
    ]
    print(f"{name}: judging {len(items)} facts as '{run_name}' ({described})")
    with metered() as meter:
        if briefs:
            result = lf.run_experiment(
                name=run_name,
                description=f"Trial on briefs {briefs}: {described}",
                data=items,
                task=task,
                evaluators=[_item_evaluator],
                run_evaluators=[_run_evaluator],
                max_concurrency=CONCURRENCY,
            )
        else:
            result = dataset.run_experiment(
                name=run_name,
                description=described,
                task=task,
                evaluators=[_item_evaluator],
                run_evaluators=[_run_evaluator],
                max_concurrency=CONCURRENCY,
            )
    marks = _marks(result.item_results)
    t = totals(marks)
    for item_result, m in zip(result.item_results, marks, strict=True):
        if m.agreement in ("false_pass", "false_fail"):
            given = parse(JudgeOutput, item_result.output)
            fact = _fact_text(item_result.item)
            print(f"\n{m.agreement}: judge {m.verdict}, you {m.expected}\n  fact: {fact}")
            print(f"  judge: {given.comment.splitlines()[0]}")
    errored = len(items) - len(result.item_results)
    rate = t.agreement_rate
    print(
        f"\nagreement: {t.agreed} of {t.compared}"
        + (f" ({rate:.0%})" if rate is not None else "")
        + f"; false passes {t.false_pass}; false fails {t.false_fail}; "
        f"judge unsure {t.judge_unsure}; your unsure {t.human_unsure}"
    )
    print(f"agreement {threshold_check(rate, at_least=JUDGE_MIN_AGREEMENT)}")
    if errored:
        print(f"errored (no verdict): {errored} facts; see the run in Langfuse")
    cost = meter.summary()
    total = cost["total"]
    print("cost: " + (f"${total:.4f}" if total is not None else "unknown"))
    print(f"run: {result.experiment_url or result.run_name}")
    verdicts: dict[str, Grade] = {}
    facts: dict[str, str] = {}
    for item_result in result.item_results:
        if isinstance(item_result.item, DatasetItem):
            verdicts[item_result.item.id] = parse(JudgeOutput, item_result.output).verdict
            facts[item_result.item.id] = _fact_text(item_result.item)
    return RunOutcome(
        code=1 if errored else 0,
        run_name=run_name,
        experiment_id=result.experiment_id,
        verdicts=verdicts,
        facts=facts,
        agreement_rate=rate,
    )


def report_consistency(outcomes: Sequence[RunOutcome]) -> float | None:
    """Print how stable the judge was across the runs and score each run's ``flip_rate``."""
    c = consistency([o.verdicts for o in outcomes])
    names = ", ".join(o.run_name for o in outcomes)
    print(f"\n--- consistency over {c.runs} runs ---")
    for o in outcomes:
        rate = o.agreement_rate
        print(f"{o.run_name}: agreement " + (f"{rate:.0%}" if rate is not None else "n/a"))
    for item_id in c.flipped:
        seen = " / ".join(o.verdicts[item_id] for o in outcomes)
        print(f"\nflipped ({seen}): {outcomes[0].facts.get(item_id, '?')}")
    flip = c.flip_rate
    summary = f"{len(c.flipped)} of {c.compared} facts changed verdict across {names}"
    print("\nflip rate: " + (f"{flip:.0%}" if flip is not None else "n/a") + f" ({summary})")
    print(f"flip rate {threshold_check(flip, at_most=JUDGE_MAX_FLIP_RATE)}")
    if c.missing:
        print(f"left out (errored in some run): {len(c.missing)} facts")
    if flip is None:
        return None
    lf = langfuse_from_env()
    for o in outcomes:
        if o.experiment_id is not None:
            lf.create_score(
                dataset_run_id=o.experiment_id, name="flip_rate", value=flip, comment=summary
            )
    lf.flush()
    return flip


def judge_trusted(outcomes: Sequence[RunOutcome], flip: float | None) -> bool:
    """Score each run's ``meets_thresholds`` and print the verdict as the last line."""
    lf = langfuse_from_env()
    every: list[str] = []
    for o in outcomes:
        found = trust_problems(
            o.agreement_rate,
            flip,
            min_agreement=JUDGE_MIN_AGREEMENT,
            max_flip_rate=JUDGE_MAX_FLIP_RATE,
        )
        every.extend(p for p in found if p not in every)
        if o.experiment_id is not None:
            lf.create_score(
                dataset_run_id=o.experiment_id,
                name="meets_thresholds",
                value=0 if found else 1,
                data_type="BOOLEAN",
                comment="; ".join(found) or "agreement and flip rate within thresholds",
            )
    lf.flush()
    if every:
        print("\n✗ judge NOT trusted: " + "; ".join(every))
        return False
    checked = "agreement and flip rate" if flip is not None else "agreement (flips not measured)"
    print(f"\n✓ judge trusted: {checked} within thresholds")
    return True


def run_judge(
    judge: Judge,
    *,
    split: str,
    name: str,
    briefs: list[int] | None,
    model: str | None,
    repeat: int,
    prompt_version: int = JUDGE_TRUE_PROMPT_VERSION,
) -> int:
    """Run a judge once as ``name``, or ``repeat`` times as ``name-run1`` … and compare them."""
    if repeat == 1:
        once = run_one(
            judge,
            split=split,
            run_name=name,
            briefs=briefs,
            model=model,
            prompt_version=prompt_version,
        )
        if once is None:
            return 2
        return max(once.code, 0 if judge_trusted([once], None) else 3)
    outcomes: list[RunOutcome] = []
    for i in range(1, repeat + 1):
        print(f"\n--- run {i} of {repeat} ---")
        outcome = run_one(
            judge,
            split=split,
            run_name=f"{name}-run{i}",
            briefs=briefs,
            model=model,
            prompt_version=prompt_version,
        )
        if outcome is None:
            return 2
        outcomes.append(outcome)
    flip = report_consistency(outcomes)
    trusted = judge_trusted(outcomes, flip)
    return max(*(o.code for o in outcomes), 0 if trusted else 3)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Calibrate a judge against the owner's grades.")
    parser.add_argument("judge", choices=[*sorted(JUDGE_BY_FOLDER), "all"])
    parser.add_argument("--split", required=True, choices=["dev", "validation"])
    parser.add_argument(
        "--name",
        required=True,
        help="say what this judge version is; with 'all' each run is named <name>-<judge>",
    )
    parser.add_argument("--briefs", type=int, nargs="*", help="only these briefs (a trial)")
    parser.add_argument("--model", help="override the factual-accuracy judge's model")
    parser.add_argument(
        "--prompt-version",
        type=int,
        default=JUDGE_TRUE_PROMPT_VERSION,
        help=(
            "the simone/judge-true version to calibrate (default: the locked version, "
            f"{JUDGE_TRUE_PROMPT_VERSION}, with the same wording the gate runs)"
        ),
    )
    parser.add_argument(
        "--repeat",
        type=int,
        default=1,
        help=f"judge repetitions (1-{MAX_REPEAT}): run it this many times and report the flip rate",
    )
    args = parser.parse_args(argv)
    if not 1 <= args.repeat <= MAX_REPEAT:
        parser.error(f"--repeat must be between 1 and {MAX_REPEAT}")
    if args.prompt_version < 1:
        parser.error("--prompt-version must be 1 or more")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if args.judge != "all":
        return run_judge(
            JUDGE_BY_FOLDER[args.judge],
            split=args.split,
            name=args.name,
            briefs=args.briefs,
            model=args.model,
            repeat=args.repeat,
            prompt_version=args.prompt_version,
        )
    codes = []
    for folder, judge in JUDGE_BY_FOLDER.items():
        print(f"\n=== {folder} ===")
        codes.append(
            run_judge(
                judge,
                split=args.split,
                name=f"{args.name}-{folder}",
                briefs=args.briefs,
                model=args.model,
                repeat=args.repeat,
                prompt_version=args.prompt_version,
            )
        )
    return max(codes)


if __name__ == "__main__":
    sys.exit(main())
