"""The load_topics command: exit codes, and a dry run never touches Langfuse."""

import json
from dataclasses import dataclass
from pathlib import Path

import pytest
from langfuse.api.core.api_error import ApiError

from scripts.load_topics import DEFAULT_FILE, main
from tests.evals.test_datasets import FakeClient, FakeItem

REAL_FILE = Path(__file__).resolve().parents[2] / "docs" / "dataset" / "simone-v1-topics.json"


@dataclass
class FlushingFake(FakeClient):
    flushed: int = 0

    def flush(self) -> None:
        self.flushed += 1


def never_called() -> FlushingFake:
    raise AssertionError("a dry run must not build the Langfuse client")


def test_default_file_is_the_v1_topics() -> None:
    assert Path("docs/dataset/simone-v1-topics.json") == DEFAULT_FILE


def test_dry_run_prints_the_split_and_never_builds_the_client(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main([str(REAL_FILE)], client_factory=never_called) == 0
    out = capsys.readouterr().out
    assert "dev (16)" in out
    assert "validation (7)" in out
    assert "heldout (7)" in out
    assert "Why do cats knock things off tables?" in out
    assert "Dry run: nothing uploaded. Add --upload to send to Langfuse." in out


def test_file_problems_exit_1_and_are_printed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "bad.json"
    document = json.loads(REAL_FILE.read_text(encoding="utf-8"))
    del document["topics"][2]["notes"]
    bad.write_text(json.dumps(document), encoding="utf-8")
    assert main([str(bad), "--upload"], client_factory=never_called) == 1
    assert "ERROR topic 3: missing field 'notes'" in capsys.readouterr().out


def test_a_split_that_cannot_be_made_exits_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    short = tmp_path / "short.json"
    document = json.loads(REAL_FILE.read_text(encoding="utf-8"))
    del document["topics"][24]  # one of the three niche topics
    short.write_text(json.dumps(document), encoding="utf-8")
    assert main([str(short)], client_factory=never_called) == 1
    assert "ERROR cannot split: category 'niche' has 2 topics, needs 3" in capsys.readouterr().out


def test_upload_success_exits_0_and_flushes(capsys: pytest.CaptureFixture[str]) -> None:
    client = FlushingFake()
    assert main([str(REAL_FILE), "--upload"], client_factory=lambda: client) == 0
    out = capsys.readouterr().out
    assert "simone/v1/dev: created (16 items)" in out
    assert len(client.datasets) == 3
    assert client.flushed == 1


def test_refused_upload_exits_1(capsys: pytest.CaptureFixture[str]) -> None:
    client = FlushingFake()
    main([str(REAL_FILE), "--upload"], client_factory=lambda: client)
    client.writes.clear()
    client.datasets["simone/v1/dev"].items.append(
        FakeItem(id="stray", input={"topic": "x"}, expected_output=None, metadata={})
    )
    assert main([str(REAL_FILE), "--upload"], client_factory=lambda: client) == 1
    out = capsys.readouterr().out
    assert "simone/v1/dev: refused" in out
    assert client.writes == []


def test_langfuse_failure_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    client = FlushingFake(get_error=ApiError(status_code=500, body="boom"))
    assert main([str(REAL_FILE), "--upload"], client_factory=lambda: client) == 2
    out = capsys.readouterr().out
    assert "Langfuse failed:" in out
    assert "re-run to finish" in out
