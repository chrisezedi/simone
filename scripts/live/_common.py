"""Shared helpers for the live API shape-check scripts (redaction and raw capture files)."""

import dataclasses
import json
import os
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel

type JSONValue = bool | int | float | str | list[JSONValue] | dict[str, JSONValue] | None

REDACTED = "[REDACTED]"
CAPTURE_DATE = "2026-11-24"
LIVE_DIR = Path(__file__).resolve().parents[2] / "docs" / "research" / "live"
SECRET_ENV_VARS = (
    "OPENROUTER_API_KEY",
    "EXA_API_KEY",
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
)


def load_secrets() -> list[str]:
    """Return the non-empty values of the secret environment variables."""
    values = (os.environ.get(name, "") for name in SECRET_ENV_VARS)
    return [value for value in values if value]


def _redact_text(text: str, secrets: list[str]) -> str:
    for secret in secrets:
        text = text.replace(secret, REDACTED)
    return text


def redact(obj: JSONValue, secrets: list[str]) -> JSONValue:
    """Replace every occurrence of each secret (in keys and strings, recursively)."""
    # Longest first so a secret that contains another one is replaced whole.
    ordered = sorted((s for s in secrets if s), key=len, reverse=True)
    return _redact(obj, ordered)


def _redact(obj: JSONValue, secrets: list[str]) -> JSONValue:
    if isinstance(obj, str):
        return _redact_text(obj, secrets)
    if isinstance(obj, list):
        return [_redact(item, secrets) for item in obj]
    if isinstance(obj, dict):
        return {_redact_text(key, secrets): _redact(value, secrets) for key, value in obj.items()}
    return obj


def write_capture(name: str, payload: JSONValue, out_dir: Path) -> Path:
    """Write ``payload`` as pretty UTF-8 JSON to ``out_dir/2026-11-24-<name>.json``."""
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{CAPTURE_DATE}-{name}.json"
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def to_json(obj: object) -> JSONValue:
    """Faithfully convert SDK objects (dataclasses, pydantic models, ...) to JSON values.

    Raises TypeError for anything it cannot represent, so nothing is silently dropped.
    """
    if obj is None or isinstance(obj, bool | int | float | str):
        return obj
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, BaseModel):
        return to_json(obj.model_dump(mode="json", by_alias=True))
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: to_json(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, Mapping):
        return {str(key): to_json(value) for key, value in obj.items()}
    if isinstance(obj, list | tuple):
        return [to_json(item) for item in obj]
    raise TypeError(f"Cannot convert {type(obj).__name__} to JSON")
