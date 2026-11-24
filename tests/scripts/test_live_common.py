"""Tests for the shared helpers used by the live API shape-check scripts."""

import dataclasses
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import BaseModel

from scripts.live._common import JSONValue, load_secrets, redact, to_json, write_capture


class TestRedact:
    def test_replaces_secret_in_string(self) -> None:
        assert redact("key=sk-abc123 end", ["sk-abc123"]) == "key=[REDACTED] end"

    def test_replaces_in_nested_dicts_and_lists(self) -> None:
        payload: JSONValue = {
            "headers": {"auth": "Bearer sk-abc123"},
            "items": ["x", {"deep": ["sk-abc123", 1]}],
        }
        assert redact(payload, ["sk-abc123"]) == {
            "headers": {"auth": "Bearer [REDACTED]"},
            "items": ["x", {"deep": ["[REDACTED]", 1]}],
        }

    def test_replaces_every_secret_and_every_occurrence(self) -> None:
        result = redact("a-one b-two a-one", ["a-one", "b-two"])
        assert result == "[REDACTED] [REDACTED] [REDACTED]"

    def test_redacts_dict_keys_too(self) -> None:
        assert redact({"sk-abc123": "v"}, ["sk-abc123"]) == {"[REDACTED]": "v"}

    def test_leaves_other_values_untouched(self) -> None:
        payload: JSONValue = {"n": 1, "f": 1.5, "b": True, "none": None, "s": "plain"}
        assert redact(payload, ["secret"]) == payload

    def test_ignores_empty_secrets(self) -> None:
        assert redact("hello", ["", ""]) == "hello"

    def test_longer_secret_wins_over_its_prefix(self) -> None:
        assert redact("abcdef", ["abc", "abcdef"]) == "[REDACTED]"

    def test_does_not_mutate_input(self) -> None:
        payload: JSONValue = {"k": ["secret"]}
        redact(payload, ["secret"])
        assert payload == {"k": ["secret"]}


class TestWriteCapture:
    def test_writes_dated_pretty_utf8_json(self, tmp_path: Path) -> None:
        path = write_capture("exa", {"title": "café", "n": [1, 2]}, tmp_path)
        assert path == tmp_path / "2026-11-24-exa.json"
        text = path.read_text(encoding="utf-8")
        assert "café" in text  # not \u-escaped
        assert "\n  " in text  # indented
        assert json.loads(text) == {"title": "café", "n": [1, 2]}

    def test_creates_missing_output_dir(self, tmp_path: Path) -> None:
        out = tmp_path / "nested" / "live"
        path = write_capture("pg", [1], out)
        assert path.exists()


class TestLoadSecrets:
    def test_returns_set_values_only(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for name in (
            "OPENROUTER_API_KEY",
            "EXA_API_KEY",
            "LANGFUSE_PUBLIC_KEY",
            "LANGFUSE_SECRET_KEY",
        ):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("OPENROUTER_API_KEY", "or-1")
        monkeypatch.setenv("LANGFUSE_SECRET_KEY", "lf-2")
        monkeypatch.setenv("EXA_API_KEY", "")
        assert sorted(load_secrets()) == ["lf-2", "or-1"]


class _Model(BaseModel):
    a: int
    when: datetime


@dataclasses.dataclass
class _Row:
    name: str
    tags: list[str]
    extra: str | None = None


class TestToJson:
    def test_passes_through_json_values(self) -> None:
        assert to_json({"a": [1, "x", None, True, 1.5]}) == {"a": [1, "x", None, True, 1.5]}

    def test_converts_tuples_dataclasses_models_and_datetimes(self) -> None:
        when = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)
        result = to_json({"t": (1, 2), "r": _Row("n", ["a"]), "m": _Model(a=1, when=when)})
        assert result == {
            "t": [1, 2],
            "r": {"name": "n", "tags": ["a"], "extra": None},
            "m": {"a": 1, "when": "2026-11-24T12:00:00Z"},
        }

    def test_rejects_unsupported_objects(self) -> None:
        with pytest.raises(TypeError):
            to_json(object())
