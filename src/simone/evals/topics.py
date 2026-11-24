"""Read the test-topics file (``docs/dataset/simone-v1-topics.json``) into rows and problems.

Nothing here raises for a bad file: invalid JSON, a wrong shape or a bad topic all come back as
``Problem``s in plain words, naming the topic by its 1-based position. A bad topic is skipped and
the good ones still load. Category, topic type and expected status values are kept as text; they
are not judged here; ``split`` refuses rows that cannot fill its allocation.
"""

import json
import random
import re
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, ValidationError
from pydantic_core import ErrorDetails, PydanticCustomError

_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _iso_date(value: object) -> object:
    """Accept ``YYYY-MM-DD`` text or null; anything else is a plain-English error."""
    if value is None or isinstance(value, date):
        return value
    if isinstance(value, str):
        text = value.strip()
        if _ISO_DATE.fullmatch(text):
            try:
                return date.fromisoformat(text)
            except ValueError:
                pass
        raise PydanticCustomError(
            "iso_date", "should be a real date in YYYY-MM-DD form, not '{value}'", {"value": value}
        )
    raise PydanticCustomError("iso_date", "should be a date in YYYY-MM-DD form or null")


IsoDate = Annotated[date | None, BeforeValidator(_iso_date)]


class _Model(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, str_strip_whitespace=True)


class ReferenceFact(_Model):
    fact: str
    source: str


class _TopicFields(_Model):
    topic: str
    category: str
    topic_type: str
    expected_status: str
    reference_facts: list[ReferenceFact]
    notes: str
    written_on: IsoDate


class TopicRow(_TopicFields):
    position: int


class _Header(_Model):
    test_name: str
    written_on: IsoDate = None
    total_topics: int | None = None


class TopicsFile(_Model):
    test_name: str
    written_on: IsoDate
    total_topics: int | None
    rows: list[TopicRow]


class Problem(_Model):
    position: int | None
    severity: Literal["error", "warning"]
    message: str


_TYPE_NAMES = {
    "string_type": "text",
    "int_type": "a whole number",
    "list_type": "a list",
    "model_type": "an object",
    "dict_type": "an object",
}


def _field_path(loc: tuple[int | str, ...]) -> str:
    path = ""
    for part in loc:
        if isinstance(part, int):
            path += f"[{part + 1}]"
        else:
            path += part if not path else f".{part}"
    return path


def _describe(error: ErrorDetails) -> str:
    path = _field_path(error["loc"])
    kind = error["type"]
    if kind == "missing":
        return f"missing field '{path}'"
    if kind == "extra_forbidden":
        return f"unknown field '{path}'"
    wanted = f"should be {_TYPE_NAMES[kind]}" if kind in _TYPE_NAMES else error["msg"]
    return f"field '{path}' {wanted}" if path else wanted


def _problems(error: ValidationError, position: int | None) -> list[Problem]:
    prefix = f"topic {position}: " if position is not None else ""
    return [
        Problem(position=position, severity="error", message=prefix + _describe(detail))
        for detail in error.errors()
    ]


def _whole_file(message: str) -> tuple[None, list[Problem]]:
    return None, [Problem(position=None, severity="error", message=message)]


def parse_topics(text: str) -> tuple[TopicsFile | None, list[Problem]]:
    """Parse the file's text. The file is None when it cannot be used as a whole."""
    try:
        data: object = json.loads(text)
    except json.JSONDecodeError as error:
        return _whole_file(
            f"the file is not valid JSON (line {error.lineno}, column {error.colno}: {error.msg})"
        )
    if not isinstance(data, dict):
        return _whole_file("the file should hold one JSON object at the top level")
    if "topics" not in data:
        return _whole_file("missing field 'topics'")
    topics: object = data["topics"]
    if not isinstance(topics, list):
        return _whole_file("field 'topics' should be a list")

    problems: list[Problem] = []
    header: _Header | None = None
    try:
        header = _Header.model_validate({k: v for k, v in data.items() if k != "topics"})
    except ValidationError as error:
        problems.extend(_problems(error, None))

    rows: list[TopicRow] = []
    for position, item in enumerate(topics, start=1):
        try:
            fields = _TopicFields.model_validate(item)
        except ValidationError as error:
            problems.extend(_problems(error, position))
            continue
        rows.append(
            TopicRow(
                position=position,
                topic=fields.topic,
                category=fields.category,
                topic_type=fields.topic_type,
                expected_status=fields.expected_status,
                reference_facts=fields.reference_facts,
                notes=fields.notes,
                written_on=fields.written_on,
            )
        )

    if header is None:
        return None, problems
    topics_file = TopicsFile(
        test_name=header.test_name,
        written_on=header.written_on,
        total_topics=header.total_topics,
        rows=rows,
    )
    return topics_file, problems


def load_topics(path: Path) -> tuple[TopicsFile | None, list[Problem]]:
    """Read and parse the topics file at ``path``. A file that cannot be read is a problem."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return _whole_file(f"could not read {path}: no such file")
    except (OSError, UnicodeDecodeError) as error:
        return _whole_file(f"could not read {path}: {error}")
    return parse_topics(text)


SplitName = Literal["dev", "validation", "heldout"]
SEED = 20261124

# (dev, validation, heldout) per category, in the fixed order the shuffle uses (spec table).
ALLOCATION: dict[str, tuple[int, int, int]] = {
    "evergreen_well_covered": (8, 3, 3),
    "evergreen_contested": (3, 1, 1),
    "current": (3, 1, 1),
    "niche": (1, 1, 1),
    "designed_to_fail": (1, 1, 1),
}


def split(rows: Sequence[TopicRow], seed: int = SEED) -> dict[SplitName, list[TopicRow]]:
    """Split rows into dev / validation / heldout, the same way every time for the same rows.

    Within each category the rows are sorted by topic text (so file order does not matter),
    shuffled with one ``random.Random(seed)``, then cut per ``ALLOCATION``. Raises ``ValueError``
    when a category does not have exactly the rows its allocation needs.
    """
    unknown = sorted({row.category for row in rows} - ALLOCATION.keys())
    if unknown:
        names = ", ".join(f"'{name}'" for name in unknown)
        raise ValueError(f"cannot split: unknown category {names}")
    rng = random.Random(seed)
    sets: dict[SplitName, list[TopicRow]] = {"dev": [], "validation": [], "heldout": []}
    for category, (dev, validation, heldout) in ALLOCATION.items():
        group = sorted((row for row in rows if row.category == category), key=lambda r: r.topic)
        needed = dev + validation + heldout
        if len(group) != needed:
            raise ValueError(
                f"cannot split: category '{category}' has {len(group)} topics, needs {needed}"
            )
        rng.shuffle(group)
        sets["dev"].extend(group[:dev])
        sets["validation"].extend(group[dev : dev + validation])
        sets["heldout"].extend(group[dev + validation :])
    return sets
