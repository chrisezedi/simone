"""Build a standalone HTML page of the human grades, read from Langfuse.

    uv run python -m scripts.grades.page docs/labels/<file>.md docs/review/<page>.html "<title>"

The grading file gives which briefs to show and their order (its trace ids). Everything shown, the
brief and every grade, is read from Langfuse. The Langfuse keys stay in this process; the page has
none, so it can be shared. Styles live in ``page.css`` next to this file and are inlined.
"""

import argparse
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from html import escape
from pathlib import Path

from langfuse import Langfuse

from agents.research.evals.langfuse_read import (
    Score,
    brief_of,
    fact_steps,
    root_step,
    scores,
    trace_steps,
)
from agents.research.pipeline.schemas import Brief, Cited, KeyPoint
from core.config import ConfigError, read_env_value
from scripts.grades.sheet import SheetError, trace_order
from scripts.load_topics import langfuse_from_env

CSS = Path(__file__).with_name("page.css")
FONTS = (
    "https://fonts.googleapis.com/css2?family=Newsreader:ital,opsz,wght@0,6..72,400;"
    "0,6..72,500;0,6..72,600;1,6..72,400&family=IBM+Plex+Sans:wght@400;500;600&display=swap"
)
FACT_GRADES = (("human-matches-quote", "Quote"), ("human-true", "True"))
# name, label, what it means, word shown in the topic list when it fails (None: never flagged)
WHOLE_GRADES: tuple[tuple[str, str, str, str | None], ...] = (
    (
        "human-not-overstated",
        "Not overstated",
        "Summary, angle, key points and caveats say no more than their facts.",
        "Overstates",
    ),
    (
        "human-disputed-credited",
        "Disputed facts credited",
        "Every disputed fact is credited to a named source it cites.",
        "Uncredited dispute",
    ),
    (
        "human-hook",
        "Surprising hook",
        "At least one hook fact is corroborated, undisputed and genuinely surprising.",
        None,
    ),
)
MARK = {
    "pass": "✓",
    "fail": "✗",
    "unsure": "?",
    "yes": "✓",
    "no": "\u2013",
    "n/a": "\u2013",
}  # en dash
WORD = {"pass": "Pass", "fail": "Fail", "unsure": "Unsure", "yes": "Yes", "no": "No", "n/a": "N/a"}


# Each human grade and the eval that grades the same thing (feature 7).
EVAL_OF = {"human-matches-quote": "judge-matches-quote", "human-true": "judge-true"}
EVAL_LABEL = {"judge-matches-quote": "grounded judge", "judge-true": "factual-accuracy judge"}


@dataclass
class Agreement:
    """Per eval: agreement where both sides said pass or fail, plus the misses and unsures."""

    compared: int = 0
    agreed: int = 0
    false_pass: int = 0  # the eval passed what the human failed
    false_fail: int = 0
    eval_unsure: int = 0
    human_unsure: int = 0
    graded: int = 0  # facts the eval graded at all

    def add(self, human: str, judged: str) -> None:
        self.graded += 1
        self.eval_unsure += judged == "unsure"
        self.human_unsure += human == "unsure"
        if human in ("pass", "fail") and judged in ("pass", "fail"):
            self.compared += 1
            self.agreed += human == judged
            self.false_pass += judged == "pass" and human == "fail"
            self.false_fail += judged == "fail" and human == "pass"


@dataclass
class _Graded:
    trace_id: str
    url: str
    brief: Brief
    facts: dict[str, dict[str, Score]] = field(default_factory=lambda: defaultdict(dict))
    whole: dict[str, Score] = field(default_factory=dict)


def _value(score: Score | None) -> str:
    if score is None:
        return "n/a"
    if isinstance(score.value, bool):
        return "yes" if score.value else "no"
    if isinstance(score.value, float):
        return "yes" if score.value >= 1 else "no"
    return score.value.lower()


def _note(score: Score | None) -> str | None:
    return (score.comment or "").strip() or None if score else None


def _load(lf: Langfuse, trace_id: str, url: str) -> _Graded:
    steps = trace_steps(lf, trace_id)
    root = root_step(steps)
    graded = _Graded(trace_id, url, brief_of(root))
    claim_of = {step_id: claim for claim, step_id in fact_steps(steps, root).items()}
    for score in scores(lf, trace_id=trace_id):
        if not score.name.startswith(("human-", "judge-")):
            continue
        subject = score.subject
        if subject and subject.kind == "observation" and subject.id in claim_of:
            graded.facts[claim_of[subject.id]][score.name] = score
        else:
            graded.whole[score.name] = score
    return graded


def _verdict(value: str, label: str) -> str:
    word = WORD.get(value, value)
    return (
        f'<span class="v v-{escape(value)}" title="{escape(label)}: {word}">'
        f'<span class="vm" aria-hidden="true">{MARK.get(value, "?")}</span>{escape(label)}</span>'
    )


def _cited(item: Cited | KeyPoint, anchor: str) -> str:
    refs = "".join(
        f'<a class="ref" href="#{anchor}-{escape(c)}">{escape(c)}</a>' for c in item.claim_ids
    )
    return f'{escape(item.text)}<span class="refs">{refs}</span>'


def _pair(label: str, human: str, judged: str | None) -> str:
    """One margin row: the label, the human grade and, when there is one, the eval's."""
    marks = f'<span class="who">you</span>{_mark(human)}'
    if judged is not None:
        marks += f'<span class="who">eval</span>{_mark(judged)}'
    differs = judged is not None and judged != human
    cls = "pair differs" if differs else "pair"
    return f'<div class="{cls}"><span class="pl">{escape(label)}</span>{marks}</div>'


def _mark(value: str) -> str:
    return (
        f'<span class="v v-{escape(value)}" title="{WORD.get(value, value)}">'
        f'<span class="vm">{MARK.get(value, "?")}</span></span>'
    )


def _fact(
    g: _Graded, claim_id: str, anchor: str, agreement: dict[str, Agreement]
) -> tuple[str, str, bool]:
    """(state, html, disagrees) for one fact; state is the worse of the two human grades."""
    claim = next(c for c in g.brief.claims if c.id == claim_id)
    sources = {s.id: s for s in g.brief.sources}
    grades = g.facts.get(claim_id, {})
    values = {name: _value(grades.get(name)) for name, _ in FACT_GRADES}
    state = (
        "fail" if "fail" in values.values() else "unsure" if "unsure" in values.values() else "pass"
    )
    if any(v not in ("pass", "fail", "unsure") for v in values.values()):
        state = "unsure"
    notes: list[str] = []
    for name, _ in FACT_GRADES:
        note = _note(grades.get(name))
        if note and note not in notes:
            notes.append(note)
    tags = ["corroborated" if claim.support == "corroborated" else "single source"]
    tags += ["disputed"] * claim.disputed + ["hook"] * claim.hook_potential
    quotes = "".join(
        f'<figure class="q"><blockquote>{escape(q.text)}</blockquote><figcaption>'
        f'<a href="{escape(sources[q.source_id].url)}" target="_blank" rel="noopener">'
        f"{escape(sources[q.source_id].publisher)}</a>"
        f'<span class="qt">{escape(sources[q.source_id].title)}</span></figcaption></figure>'
        for q in claim.quotes
    )
    margin, eval_notes, disagrees = [], [], False
    for name, label in FACT_GRADES:
        eval_name = EVAL_OF[name]
        judged_score = grades.get(eval_name)
        judged = _value(judged_score) if judged_score else None
        margin.append(_pair(label, values[name], judged))
        if judged is None:
            continue
        agreement.setdefault(eval_name, Agreement()).add(values[name], judged)
        clash = judged in ("pass", "fail") and values[name] in ("pass", "fail")
        disagrees |= clash and judged != values[name]
        comment = _note(judged_score)
        if comment:
            lines = "".join(f"<li>{escape(line)}</li>" for line in comment.split("\n")[1:])
            first = escape(comment.split("\n")[0])
            eval_notes.append(
                f'<div class="enote{" differs" if judged != values[name] else ""}">'
                f"<b>{escape(EVAL_LABEL[eval_name])}: {WORD.get(judged, judged)}.</b> {first}"
                + (f"<ul>{lines}</ul>" if lines else "")
                + "</div>"
            )
    body = (
        f'<p class="fline"><span class="fid">{escape(claim.id)}</span>{escape(claim.text)}</p>'
        f'<p class="tags">{", ".join(tags)}</p>{quotes}'
        + "".join(f'<p class="note">{escape(n)}</p>' for n in notes)
        + "".join(eval_notes)
    )
    return (
        state,
        (
            f'<article class="fact f-{state}{" disagree" if disagrees else ""}" '
            f'id="{anchor}-{escape(claim.id)}">'
            f'<div class="margin">{"".join(margin)}</div><div class="fbody">{body}</div></article>'
        ),
        disagrees,
    )


def _topic(number: int, g: _Graded, agreement: dict[str, Agreement]) -> tuple[str, str, int, int]:
    """(nav item, section, facts with a problem, brief-level problems)."""
    brief, anchor = g.brief, f"topic-{number}"
    states, facts_html = [], []
    disagreements = 0
    for claim in brief.claims:
        state, html, disagrees = _fact(g, claim.id, anchor, agreement)
        states.append(state)
        facts_html.append(html)
        disagreements += disagrees
    rows, flags = [], []
    for name, label, meaning, flag in WHOLE_GRADES:
        score = g.whole.get(name)
        value = _value(score)
        if flag and value in ("fail", "unsure"):
            flags.append(flag)
        note = _note(score) if value != "pass" else None
        rows.append(
            f'<div class="wrow w-{escape(value)}"><div class="wl"><span class="wn">{escape(label)}'
            f'</span><span class="wd">{escape(meaning)}</span></div>'
            f'<div class="wv">{_verdict(value, WORD.get(value, value))}</div>'
            + (f'<p class="note">{escape(note)}</p>' if note else "")
            + "</div>"
        )
    other = g.whole.get("human-other-issues")
    other_html = ""
    if other and isinstance(other.value, str):
        items = [line.removeprefix("- ") for line in other.value.split("\n") if line.strip()]
        other_html = (
            '<div class="other"><h4>Other things the reviewer noticed</h4><ul>'
            + "".join(f"<li>{escape(i)}</li>" for i in items)
            + "</ul></div>"
        )
    problems = sum(1 for s in states if s != "pass")
    status = "has-p" if problems or flags else "clean"
    status += " has-d" if disagreements else ""
    dots = "".join(f'<i class="d d-{s}"></i>' for s in states)
    nav = (
        f'<li class="{status}"><a href="#{anchor}"><span class="nt">'
        f'<span class="nn">{number}</span>'
        f'{escape(brief.topic)}</span><span class="strip" aria-label="{len(states)} facts, '
        f'{problems} with a problem">{dots}</span>'
        + "".join(f'<span class="flag">{escape(f)}</span>' for f in flags)
        + (f'<span class="flag dis">{disagreements} disagree</span>' if disagreements else "")
        + "</a></li>"
    )
    meta = f"{len(states)} facts, " + (
        f"{problems} with a problem" if problems else "no fact problems"
    )
    if flags:
        meta += ". Brief: " + ", ".join(flags).lower()
    if disagreements:
        meta += f". The judges disagree with you on {disagreements}"
    key_points = "".join(f"<li>{_cited(k, anchor)}</li>" for k in brief.key_points)
    caveats = "".join(f"<li>{_cited(c, anchor)}</li>" for c in brief.caveats) or "<li>None</li>"
    # Only old briefs have an angle; a brief that answers a question has none.
    angle = (
        f'<p><span class="lab">Angle</span> {_cited(brief.angle, anchor)}</p>'
        if brief.angle is not None
        else ""
    )
    section = f"""
<section class="topic {status}" id="{anchor}">
  <header class="th"><p class="bn">Brief {number}</p><h2>{escape(brief.topic)}</h2>
    <p class="meta">{escape(meta)}. <a href="{escape(g.url)}" target="_blank" rel="noopener">Open this run in Langfuse</a></p>
  </header>
  <div class="brief">
    <h3>What Simone wrote</h3>
    <p class="lede">{_cited(brief.summary, anchor)}</p>
    {angle}
    <h4>Key points</h4><ul class="kp">{key_points}</ul>
    <h4>Caveats</h4><ul class="kp">{caveats}</ul>
  </div>
  <div class="whole"><h3>Grades for the whole brief</h3>{"".join(rows)}{other_html}</div>
  <h3 class="fh">Facts, with grades in the margin</h3>
  <div class="facts">{"".join(facts_html)}</div>
</section>"""  # noqa: E501
    return nav, section, problems, len(flags)


def _agreement_html(agreement: dict[str, Agreement]) -> str:
    if not agreement:
        return ""
    rows = []
    for name in ("judge-true", "judge-matches-quote"):
        a = agreement.get(name)
        if a is None:
            continue
        share = f"{a.agreed / a.compared:.0%}" if a.compared else "n/a"
        both = f"{a.agreed} of {a.compared} where both said pass or fail"
        false_pass_class = "bad" if a.false_pass else ""
        rows.append(
            f'<div class="ag"><p class="agn">{escape(EVAL_LABEL[name])}</p>'
            f"<p><b>{share}</b> agreement ({both})</p>"
            f'<p class="{false_pass_class}">{a.false_pass} false passes '
            "(it passed what you failed)</p>"
            f"<p>{a.false_fail} false fails (it failed what you passed)</p>"
            f"<p>unsure: eval {a.eval_unsure}, you {a.human_unsure} "
            f"(of {a.graded} graded)</p></div>"
        )
    return (
        '<div class="agree"><h2>Evals against your grades</h2>'
        + "".join(rows)
        + '<label class="toggle"><input type="checkbox" '
        "onchange=\"document.body.classList.toggle('dis',this.checked)\"> "
        "Show only disagreements</label></div>"
    )


def render(briefs: list[_Graded], title: str) -> str:
    navs, sections = [], []
    fact_count = fact_problems = brief_problems = 0
    agreement: dict[str, Agreement] = {}
    for number, graded in enumerate(briefs, start=1):
        nav, section, problems, flags = _topic(number, graded, agreement)
        navs.append(nav)
        sections.append(section)
        fact_count += len(graded.brief.claims)
        fact_problems += problems
        brief_problems += flags
    today = datetime.now(UTC).strftime("%-d %B %Y")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(title)}</title>
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="{FONTS}" rel="stylesheet">
<style>
{CSS.read_text()}</style></head>
<body>
<div class="layout">
<aside>
  <h1>{escape(title)}</h1>
  <p class="intro">Your grades for each brief, read from Langfuse on {today}. Each square is one fact: green passed, red failed, yellow unsure.</p>
  <div class="totals"><div><b>{len(briefs)}</b><span>briefs</span></div><div><b>{fact_problems}</b><span>of {fact_count} facts with a problem</span></div><div><b>{brief_problems}</b><span>brief-level problems</span></div></div>
  <label class="toggle"><input type="checkbox" onchange="document.body.classList.toggle('only',this.checked)"> Show only problems</label>
  {_agreement_html(agreement)}
  <nav aria-label="Topics"><ol>{"".join(navs)}</ol></nav>
  <div class="legend">
    <p><b>Quote</b>: the quote backs the fact at the same strength.</p>
    <p><b>True</b>: the fact is correct by current best evidence.</p>
    <p>In each fact's margin, <b>you</b> is your grade and <b>eval</b> the judge's. A highlighted row means they differ; a fact counts as a disagreement only when one said pass and the other fail.</p>
    <p>Whole-brief grades are explained next to each one.</p>
  </div>
</aside>
<main>{"".join(sections)}</main>
</div>
</body></html>
"""  # noqa: E501


EXPERIMENTS_SINCE = datetime(2026, 11, 1, tzinfo=UTC)
_ITEM_ID = re.compile(r"^[a-z-]+-([0-9a-f]{32})-(C\d+)$")


def _latest_run_id(lf: Langfuse, run_name: str) -> str:
    """The id of the latest experiment run with this name (Langfuse appends a timestamp)."""
    runs = [
        e
        for e in lf.api.experiments.list(from_start_time=EXPERIMENTS_SINCE, limit=100).data
        if e.name == run_name or e.name.startswith(f"{run_name} - ")
    ]
    if not runs:
        raise LookupError(f"no experiment run named {run_name!r}")
    latest: str = max(runs, key=lambda e: e.start_time).id
    return latest


def judge_results(lf: Langfuse, run_name: str, as_name: str) -> dict[tuple[str, str], Score]:
    """A judge run's verdicts, keyed by (graded run's trace id, claim id), renamed ``as_name``.

    Each run item judged one calibration item, whose id names the graded fact
    (``<judge>-<trace id>-<claim id>``); the verdict is the ``verdict`` score on the item's trace.
    """
    run_id = _latest_run_id(lf, run_name)
    fact_of: dict[str, tuple[str, str]] = {}  # judge trace id -> (graded trace id, claim id)
    cursor: str | None = None
    while True:
        page = lf.api.experiments.list_items(
            from_start_time=EXPERIMENTS_SINCE, experiment_id=run_id, limit=100, cursor=cursor
        )
        for item in page.data:
            found = _ITEM_ID.match(item.experiment_item_id or "")
            if found and item.trace_id:
                fact_of[item.trace_id] = (found.group(1), found.group(2))
        cursor = page.meta.cursor
        if not cursor or not page.data:
            break
    results: dict[tuple[str, str], Score] = {}
    for score in scores(lf, name="verdict"):
        subject = score.subject
        trace = subject.trace_id or subject.id if subject else None
        if trace in fact_of:
            results[fact_of[trace]] = score.model_copy(update={"name": as_name})
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the grades page from Langfuse.")
    parser.add_argument("sheet", type=Path, help="grading file: which briefs, in which order")
    parser.add_argument("out", type=Path, help="HTML file to write")
    parser.add_argument("title", help="page title")
    parser.add_argument(
        "--factual-run", help="factual-accuracy judge run to show beside your grades"
    )
    parser.add_argument("--grounded-run", help="grounded judge run to show beside your grades")
    args = parser.parse_args(argv)
    try:
        order = trace_order(args.sheet)
        if not order:
            raise SheetError(f"no trace ids in {args.sheet}")
        lf = langfuse_from_env()
        base_url = read_env_value("LANGFUSE_BASE_URL")
        project = lf.api.projects.get().data[0].id
        briefs = [_load(lf, t, f"{base_url}/project/{project}/traces/{t}") for t in order]
        for run_name, as_name in (
            (args.factual_run, "judge-true"),
            (args.grounded_run, "judge-matches-quote"),
        ):
            if run_name is None:
                continue
            found = judge_results(lf, run_name, as_name)
            for graded in briefs:
                for claim in graded.brief.claims:
                    score = found.get((graded.trace_id, claim.id))
                    if score is not None:
                        graded.facts[claim.id][as_name] = score
            print(f"{run_name}: {len(found)} verdicts")
    except (SheetError, ConfigError, LookupError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    args.out.write_text(render(briefs, args.title))
    print(f"{args.out}: {len(briefs)} briefs")
    return 0


if __name__ == "__main__":
    sys.exit(main())
