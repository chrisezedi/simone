"""Upload human grades from a grading file to Langfuse.

    uv run python -m scripts.grades.upload docs/labels/<file>.md [brief numbers...]

For each brief: adds one ``fact Cn`` step per fact under the existing trace's brief step (once;
re-runs reuse them), then sends the grades as ``human-*`` scores, per fact on its step and per
brief on the trace. Scores have fixed ids and keep their first timestamp, so re-running after an
edit replaces a grade instead of adding a second one (Langfuse replaces a score only when id,
name and date all match, and allows just 50 score deletions a day).
"""

import argparse
import base64
import json
import sys
from datetime import timedelta
from pathlib import Path

from langfuse import Langfuse
from opentelemetry import trace as otel
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags

from agents.research.evals.langfuse_read import (
    FACT_PREFIX,
    Step,
    brief_of,
    fact_steps,
    root_step,
    trace_steps,
)
from agents.research.evals.scores import (
    GradeScore,
    boolean,
    categorical,
    ensure_configs,
    write_scores,
)
from agents.research.pipeline.schemas import Brief
from core.config import ConfigError, read_env_value
from scripts.grades.sheet import BriefGrades, SheetError, read_sheet
from scripts.load_topics import LANGFUSE_VARIABLES, langfuse_from_env

HUMAN_SCORES = [
    categorical("human-matches-quote", "Per fact: the quote backs the fact at the same strength."),
    categorical("human-true", "Per fact: the fact is correct by current best evidence."),
    categorical(
        "human-not-overstated",
        "Whole brief: summary, angle, key points and caveats say no more than their facts.",
    ),
    categorical(
        "human-disputed-credited",
        "Whole brief: every disputed fact is credited to a specific named source it cites.",
    ),
    boolean(
        "human-hook",
        "Whole brief: at least one hook fact is corroborated, not disputed and genuinely "
        "surprising.",
    ),
]
OTHER_ISSUES = "human-other-issues"
TEXT_LIMIT = 500


def _keys() -> tuple[str, str, str]:
    values: list[str] = []
    for name in LANGFUSE_VARIABLES:
        value = read_env_value(name)
        if value is None:
            raise ConfigError(f"missing required environment variable {name}")
        values.append(value)
    return values[0], values[1], values[2]


def _fact_output(brief: Brief, claim_id: str) -> str:
    claim = next(c for c in brief.claims if c.id == claim_id)
    sources = {s.id: s for s in brief.sources}
    return json.dumps(
        {
            "fact": claim.text,
            "support": claim.support,
            "disputed": claim.disputed,
            "hook_potential": claim.hook_potential,
            "quotes": [
                {
                    "source": f"{q.source_id}: {sources[q.source_id].publisher}, "
                    f"{sources[q.source_id].title}",
                    "url": sources[q.source_id].url,
                    "quote": q.text,
                }
                for q in claim.quotes
            ],
        }
    )


def _add_fact_steps(trace_id: str, root: Step, brief: Brief, missing: list[str]) -> dict[str, str]:
    """Create ``fact Cn`` steps at the end of the original run, so its timings don't change."""
    if not missing:
        return {}
    if root.end_time is None or root.environment is None:
        raise LookupError("the brief step has no end time or environment")
    public_key, secret_key, base_url = _keys()
    at_ns = int((root.end_time - timedelta(milliseconds=1)).timestamp() * 1e9)
    auth = base64.b64encode(f"{public_key}:{secret_key}".encode()).decode()
    provider = TracerProvider()
    provider.add_span_processor(
        SimpleSpanProcessor(
            OTLPSpanExporter(
                endpoint=f"{base_url}/api/public/otel/v1/traces",
                headers={"Authorization": f"Basic {auth}", "x-langfuse-ingestion-version": "4"},
            )
        )
    )
    tracer = provider.get_tracer("simone-grades")
    parent = otel.set_span_in_context(
        NonRecordingSpan(
            SpanContext(
                trace_id=int(trace_id, 16),
                span_id=int(root.id, 16),
                is_remote=True,
                trace_flags=TraceFlags(TraceFlags.SAMPLED),
            )
        )
    )
    created: dict[str, str] = {}
    for claim_id in missing:
        span = tracer.start_span(f"{FACT_PREFIX}{claim_id}", context=parent, start_time=at_ns)
        span.set_attribute("langfuse.observation.type", "span")
        span.set_attribute("langfuse.environment", root.environment)
        span.set_attribute(
            "langfuse.observation.input", json.dumps({"topic": brief.topic, "claim_id": claim_id})
        )
        span.set_attribute("langfuse.observation.output", _fact_output(brief, claim_id))
        span.end(end_time=at_ns)
        created[claim_id] = format(span.get_span_context().span_id, "016x")
    provider.force_flush()
    provider.shutdown()
    return created


def _grades(sheet: BriefGrades, steps: dict[str, str]) -> list[GradeScore]:
    out: list[GradeScore] = []
    for fact in sheet.facts:
        for name, value in (("human-matches-quote", fact.matches_quote), ("human-true", fact.true)):
            out.append(GradeScore(name, value, fact.note, fact.claim_id, steps[fact.claim_id]))
    brief_note = sheet.note

    def whole(name: str, value: str) -> GradeScore:
        return GradeScore(name, value, brief_note if value != "pass" else "", "brief", None)

    out.append(whole("human-not-overstated", sheet.not_overstated))
    if sheet.disputed_credited != "n/a":
        out.append(whole("human-disputed-credited", sheet.disputed_credited))
    out.append(GradeScore("human-hook", sheet.hook, "", "brief", None))
    if sheet.other_issues:
        text = "\n".join(f"- {issue}" for issue in sheet.other_issues)[:TEXT_LIMIT]
        out.append(GradeScore(OTHER_ISSUES, text, "", "brief", None, text=True))
    return out


def upload_brief(lf: Langfuse, sheet: BriefGrades, configs: dict[str, str]) -> str:
    steps = trace_steps(lf, sheet.trace_id)
    root = root_step(steps)
    brief = brief_of(root)
    claim_ids = {c.id for c in brief.claims}
    graded = {f.claim_id for f in sheet.facts}
    if claim_ids != graded:
        raise SheetError(
            f"brief {sheet.number}: facts differ from the run: {sorted(claim_ids ^ graded)}"
        )
    existing_steps = fact_steps(steps, root)
    missing = [c.id for c in brief.claims if c.id not in existing_steps]
    fact_ids = {**existing_steps, **_add_fact_steps(sheet.trace_id, root, brief, missing)}

    write_scores(lf, sheet.trace_id, root.environment, _grades(sheet, fact_ids), configs)
    return f"brief {sheet.number}: {len(fact_ids)} fact steps ({len(missing)} new), grades sent"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else None)
    parser.add_argument("sheet", type=Path, help="grading file, e.g. docs/labels/...-grades.md")
    parser.add_argument("briefs", type=int, nargs="*", help="brief numbers (default: all)")
    args = parser.parse_args(argv)
    try:
        sheets = read_sheet(args.sheet)
        chosen = [s for s in sheets if not args.briefs or s.number in args.briefs]
        lf = langfuse_from_env()
        configs = ensure_configs(lf, HUMAN_SCORES)
        for sheet in chosen:
            print(upload_brief(lf, sheet, configs))
    except (SheetError, ConfigError, LookupError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
