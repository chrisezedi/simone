"""Read a grading file (``docs/labels/*.md``) into typed grades."""

import re
from dataclasses import dataclass
from pathlib import Path

GRADES = ("pass", "fail", "unsure")
_BRIEF_SPLIT = re.compile(r"\n## (\d+)\. ")
_TRACE = re.compile(r"Trace: `([0-9a-f]{32})`")
_FACT = re.compile(
    r"#### (C\d+) ·.*?- \*\*M2 matches its quote:\*\* (\w+)\n"
    r"- \*\*M3 true:\*\* (\w+)\n- \*\*Note:\*\*([^\n]*)",
    re.S,
)


class SheetError(Exception):
    """The grading file is not in the expected shape."""


@dataclass(frozen=True)
class FactGrade:
    claim_id: str
    matches_quote: str
    true: str
    note: str


@dataclass(frozen=True)
class BriefGrades:
    number: int
    trace_id: str
    facts: tuple[FactGrade, ...]
    not_overstated: str
    disputed_credited: str  # pass / fail / unsure, or "n/a" when the brief has no disputed facts
    hook: bool
    note: str
    other_issues: tuple[str, ...]


def _field(section: str, label: str, number: int) -> str:
    found = re.search(re.escape(label) + r":\*\* ([^\n]*)", section)
    if found is None:
        raise SheetError(f"brief {number}: missing '{label}'")
    return found.group(1).strip()


def _grade(value: str, what: str, number: int, *, allow_na: bool = False) -> str:
    if value in GRADES or (allow_na and value.startswith("n/a")):
        return "n/a" if value.startswith("n/a") else value
    raise SheetError(f"brief {number}: {what} is {value!r}, expected pass, fail or unsure")


def _brief(number: int, body: str) -> BriefGrades:
    trace = _TRACE.search(body)
    if trace is None:
        raise SheetError(f"brief {number}: no trace id")
    facts = tuple(
        FactGrade(
            claim_id=m.group(1),
            matches_quote=_grade(m.group(2), f"{m.group(1)} M2", number),
            true=_grade(m.group(3), f"{m.group(1)} M3", number),
            note=m.group(4).strip(),
        )
        for m in _FACT.finditer(body)
    )
    if "### Whole brief" not in body:
        raise SheetError(f"brief {number}: no whole-brief section")
    whole = body[body.index("### Whole brief") :]
    hook = _field(whole, "N1 has a genuinely surprising hook (1 or 0)", number)
    if hook not in ("0", "1"):
        raise SheetError(f"brief {number}: N1 is {hook!r}, expected 1 or 0")
    note = re.search(r"- \*\*Note:\*\*([^\n]*)", whole)
    other_part = whole.split("**Other issues:**", 1)
    other = (
        re.findall(r"^  - (.*)$", other_part[1].split("\n---")[0], re.M)
        if len(other_part) == 2
        else []
    )
    return BriefGrades(
        number=number,
        trace_id=trace.group(1),
        facts=facts,
        not_overstated=_grade(_field(whole, "M4 not overstated", number), "M4", number),
        disputed_credited=_grade(
            _field(whole, "M5 disputed facts credited to a named source", number),
            "M5",
            number,
            allow_na=True,
        ),
        hook=hook == "1",
        note=note.group(1).strip() if note else "",
        other_issues=tuple(other),
    )


def read_sheet(path: Path) -> list[BriefGrades]:
    """Every brief in the grading file, in file order. ``SheetError`` on a blank or bad grade."""
    parts = _BRIEF_SPLIT.split(path.read_text())
    return [_brief(int(parts[i]), parts[i + 1]) for i in range(1, len(parts), 2)]


def trace_order(path: Path) -> list[str]:
    """Trace ids in the order the grading file lists them (brief 1 first)."""
    return _TRACE.findall(path.read_text())
