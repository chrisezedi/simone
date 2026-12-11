"""Build the judge calibration datasets from a graded run: Simone's facts plus the owner's grades.

    uv run python -m scripts.build_judge_datasets docs/labels/<grading file>.md --split dev
    uv run python -m scripts.build_judge_datasets docs/labels/<grading file>.md --split dev --upload

Without ``--upload`` it is a dry run: it reads Langfuse, builds every item and prints what it
would send, writing nothing. With ``--upload`` it creates ``simone/judges/true/<split>`` and
``simone/judges/grounded/<split>`` if needed and writes one item per fact; items have fixed ids,
so re-running replaces them. Exit codes: 0 done, 1 the grading file doesn't match the runs,
2 setup problem.

The grades come from the grading file (where they are written; the same grades are on the run's
``fact Cn`` steps in Langfuse). Page text comes from the copy saved in Postgres for new runs, else
from the run's ``extract`` inputs in Langfuse; pages are never re-downloaded.
"""

import argparse
import sys
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from langfuse import Langfuse

from agents.research.evals.judges.calibration import (
    DESCRIPTIONS,
    JUDGES,
    CalibrationItem,
    GradedFact,
    Judge,
    dataset_name,
    grounded_item,
    true_item,
)
from agents.research.evals.judges.page_text import EXTRACT_STEP, page_texts
from agents.research.evals.langfuse_read import ROOT_STEP, brief_of, root_step, trace_steps
from core.config import ConfigError, load_settings_from_env
from core.db.briefs_repo import get_source_pages_for_trace
from core.db.connection import make_engine, session_factory
from scripts.grades.sheet import BriefGrades, SheetError, read_sheet
from scripts.load_topics import langfuse_from_env

RUN_NAME = "research-agent-corroboration-ignores-minor-details"  # run 4: the graded dev run


def build_items(
    lf: Langfuse, sheets: list[BriefGrades], saved_pages: dict[str, dict[str, str]]
) -> dict[Judge, list[CalibrationItem]]:
    items: dict[Judge, list[CalibrationItem]] = {judge: [] for judge in JUDGES}
    for sheet in sheets:
        steps = trace_steps(lf, sheet.trace_id, with_io=(ROOT_STEP, EXTRACT_STEP))
        brief = brief_of(root_step(steps))
        grades = {
            f.claim_id: GradedFact(f.claim_id, f.matches_quote, f.true, f.note) for f in sheet.facts
        }
        if set(grades) != {c.id for c in brief.claims}:
            raise SheetError(f"brief {sheet.number}: the graded facts don't match the run's facts")
        saved = saved_pages.get(sheet.trace_id, {})
        pages = page_texts(steps, saved.copy)
        for claim in brief.claims:
            grade = grades[claim.id]
            items["true"].append(
                true_item(sheet.trace_id, brief, claim, grade, sheet.number, RUN_NAME)
            )
            items["grounded"].append(
                grounded_item(sheet.trace_id, brief, claim, grade, pages, sheet.number, RUN_NAME)
            )
    return items


def _summary(items: list[CalibrationItem]) -> str:
    grades = Counter(
        str(i.expected_output.get("grade")) for i in items if isinstance(i.expected_output, dict)
    )
    return ", ".join(f"{g} {n}" for g, n in sorted(grades.items()))


def upload(lf: Langfuse, items: dict[Judge, list[CalibrationItem]], split: str) -> None:
    existing = {d.name for d in lf.api.datasets.list(limit=100).data}
    for judge, judge_items in items.items():
        name = dataset_name(judge, split)
        if name not in existing:
            lf.create_dataset(
                name=name,
                description=DESCRIPTIONS[judge],
                metadata={"run": RUN_NAME, "split": split},
            )
        for item in judge_items:
            lf.create_dataset_item(
                dataset_name=name,
                id=item.id,
                input=item.input,
                expected_output=item.expected_output,
                metadata=item.metadata,
            )
    lf.flush()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the judge calibration datasets.")
    parser.add_argument("sheet", type=Path, help="grading file, e.g. docs/labels/...-grades.md")
    parser.add_argument("--split", required=True, choices=["dev", "validation"])
    parser.add_argument(
        "--upload", action="store_true", help="write to Langfuse (default: dry run)"
    )
    args = parser.parse_args(argv)
    try:
        sheets = read_sheet(args.sheet)
        settings = load_settings_from_env()
        lf = langfuse_from_env()
    except (SheetError, ConfigError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    sessions = session_factory(make_engine(settings.database_url))
    with sessions() as session:
        saved = {
            s.trace_id: {
                k: p.text for k, p in get_source_pages_for_trace(session, s.trace_id).items()
            }
            for s in sheets
        }
    try:
        items = build_items(lf, sheets, saved)
    except (SheetError, LookupError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    for judge, judge_items in items.items():
        missing_pages = sum(i.missing_pages > 0 for i in judge_items)
        note = f"; {missing_pages} with a missing page" if judge == "grounded" else ""
        print(
            f"{dataset_name(judge, args.split)}: {len(judge_items)} items "
            f"(expected grades: {_summary(judge_items)}{note})"
        )
    if not args.upload:
        print("dry run: nothing was written (add --upload to write)")
        return 0
    upload(lf, items, args.split)
    print("uploaded")
    return 0


if __name__ == "__main__":
    sys.exit(main())
