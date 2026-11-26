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

Each run is a named experiment on ``simone/judges/<judge>/<split>``. Every fact gets the judge's
``verdict`` and an ``agreement`` mark (agree, false_pass, false_fail, not_compared); the run gets
its totals. Compare runs in Langfuse (Datasets > the judge's dataset > Experiments > Compare).
Exit codes: 0 done, 1 some facts errored (no verdict), 2 setup problem.
"""

import argparse
import asyncio
import sys
from collections.abc import Callable, Sequence

from langfuse import Evaluation, Langfuse
from langfuse.api import DatasetItem, NotFoundError
from langfuse.experiment import ExperimentItemResult, TaskFunction

from scripts.load_topics import langfuse_from_env
from simone.config import JEV_MODEL, JUDGE_PINS, ConfigError, load_settings_from_env
from simone.costs import metered
from simone.evals.judges.calibrate import (
    ItemMark,
    JudgeOutput,
    factual_accuracy_task,
    grounded_task,
    mark,
    parse,
    run_metadata,
    totals,
)
from simone.evals.judges.calibration import FOLDERS, Judge, dataset_name
from simone.evals.judges.factual_accuracy import JUDGE_TRUE_PROMPT
from simone.llm.client import LLMClient
from simone.pipeline.jev import JevClient, support_wording_id
from simone.pipeline.prompt_store import LangfusePromptSource, PromptUnavailableError
from simone.search.exa_search import ExaSearch

JUDGE_BY_FOLDER: dict[str, Judge] = {folder: judge for judge, folder in FOLDERS.items()}
CONCURRENCY = 6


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


def _build_task(judge: Judge, lf: Langfuse, model: str | None) -> tuple[TaskFunction, str]:
    settings = load_settings_from_env()
    if judge == "grounded":
        return _task(grounded_task(jev=JevClient(settings.openrouter_api_key))), str(
            run_metadata("grounded", JEV_MODEL, None, wording=support_wording_id())
        )
    pins = JUDGE_PINS
    if model is not None:
        pin = pins.steps["judge_true"].model_copy(update={"model": model})
        pins = pins.model_copy(update={"steps": {"judge_true": pin}})
    try:
        prompt = LangfusePromptSource(lf).get(JUDGE_TRUE_PROMPT)
    except PromptUnavailableError as error:
        raise SetupError(error.error_detail()) from None
    llm = LLMClient(settings, pins, tracing_enabled=False)
    run = factual_accuracy_task(
        search=ExaSearch(settings.exa_api_key, pins), llm=llm, prompt=prompt
    )
    used = pins.steps["judge_true"].model
    return _task(run), str(run_metadata("factual-accuracy", used, prompt))


def run_one(
    judge: Judge, *, split: str, run_name: str, briefs: list[int] | None, model: str | None
) -> int:
    """Run one judge over its calibration dataset as the experiment ``run_name``."""
    name = dataset_name(judge, split)
    try:
        lf = langfuse_from_env()
        try:
            dataset = lf.get_dataset(name)
        except NotFoundError:
            raise SetupError(
                f"no dataset {name}: build it with scripts.build_judge_datasets"
            ) from None
        task, described = _build_task(judge, lf, model)
    except (ConfigError, SetupError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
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
            fact = item_result.item.input if isinstance(item_result.item, DatasetItem) else None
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
    if errored:
        print(f"errored (no verdict): {errored} facts; see the run in Langfuse")
    cost = meter.summary()
    total = cost["total"]
    print("cost: " + (f"${total:.4f}" if total is not None else "unknown"))
    print(f"run: {result.experiment_url or result.run_name}")
    return 1 if errored else 0


def main(argv: Sequence[str] | None = None) -> int:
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
    args = parser.parse_args(argv)
    if args.judge != "all":
        return run_one(
            JUDGE_BY_FOLDER[args.judge],
            split=args.split,
            run_name=args.name,
            briefs=args.briefs,
            model=args.model,
        )
    codes = []
    for folder, judge in JUDGE_BY_FOLDER.items():
        print(f"\n=== {folder} ===")
        codes.append(
            run_one(
                judge,
                split=args.split,
                run_name=f"{args.name}-{folder}",
                briefs=args.briefs,
                model=args.model,
            )
        )
    return max(codes)


if __name__ == "__main__":
    sys.exit(main())
