"""The run_experiment command: arguments, exit codes and what it prints. No network."""

from dataclasses import dataclass, field
from datetime import datetime

import pytest

from scripts.run_experiment import Setup, StartupError, default_name, main
from simone.config import ConfigError
from tests.evals.test_experiment import FakeBriefs, FakeLangfuse, dataset_item, langfuse_with

NOW = datetime(2026, 11, 25, 14, 30, 59)


@dataclass
class Flushes:
    count: int = 0

    def flush(self) -> None:
        self.count += 1


@dataclass
class Fixture:
    langfuse: FakeLangfuse
    briefs: FakeBriefs = field(default_factory=FakeBriefs)
    flushes: Flushes = field(default_factory=Flushes)
    built: int = 0

    def setup(self) -> Setup:
        self.built += 1
        return Setup(
            deps=self.briefs.deps(),
            langfuse=self.langfuse,
            max_concurrency=2,
            flush=self.flushes.flush,
        )


def never_built() -> Setup:
    raise AssertionError("bad arguments must not build anything")


def two_topics() -> Fixture:
    langfuse, _ = langfuse_with(
        dataset_item({"topic": "why we procrastinate"}, "i1"),
        dataset_item({"topic": "bad topic"}, "i2"),
    )
    return Fixture(langfuse=langfuse, briefs=FakeBriefs(fail=["bad topic"]))


def test_default_name_is_the_local_date_and_time() -> None:
    assert default_name(NOW) == "2026-11-25 14:30"


@pytest.mark.parametrize(
    "argv", [[], ["prod"], ["dev", "extra"], ["dev", "--name"], ["dev", "--name", "  "]]
)
def test_bad_arguments_exit_1(argv: list[str]) -> None:
    assert main(argv, setup=never_built, now=lambda: NOW) == 1


def test_help_exits_0() -> None:
    assert main(["--help"], setup=never_built, now=lambda: NOW) == 0


def test_a_finished_run_exits_0_and_prints_progress_link_and_counts(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fixture = two_topics()

    assert main(["dev", "--name", "baseline"], setup=fixture.setup, now=lambda: NOW) == 0

    out = capsys.readouterr().out
    lines = out.splitlines()
    progress = [line for line in lines if "why we procrastinate" in line or "bad topic" in line]
    assert len(progress) == 2
    assert any("complete" in line and "B" in line for line in progress)
    assert any("error" in line and "bad topic" in line for line in progress)
    assert "https://lf/x" in out
    assert "2 topics: 1 complete, 1 error" in out
    assert fixture.langfuse.asked == ["simone/v1/dev"]
    assert fixture.langfuse.datasets["simone/v1/dev"].calls[0]["name"] == "baseline"
    assert fixture.flushes.count == 1


def test_the_default_name_is_used_when_none_is_given() -> None:
    fixture = two_topics()
    assert main(["dev"], setup=fixture.setup, now=lambda: NOW) == 0
    assert fixture.langfuse.datasets["simone/v1/dev"].calls[0]["name"] == "2026-11-25 14:30"


@pytest.mark.parametrize(
    "error",
    [
        ConfigError("missing required environment variable EXA_API_KEY"),
        StartupError("database unreachable (OperationalError)"),
    ],
)
def test_a_setup_failure_exits_2_with_a_plain_message(
    error: Exception, capsys: pytest.CaptureFixture[str]
) -> None:
    def failing() -> Setup:
        raise error

    assert main(["dev"], setup=failing, now=lambda: NOW) == 2
    assert f"Couldn't start: {error}" in capsys.readouterr().out


def test_a_missing_dataset_exits_2_and_still_flushes(capsys: pytest.CaptureFixture[str]) -> None:
    fixture = Fixture(langfuse=FakeLangfuse(datasets={}, error=ConnectionError("refused")))

    assert main(["validation"], setup=fixture.setup, now=lambda: NOW) == 2

    out = capsys.readouterr().out
    assert "Couldn't start: could not fetch dataset simone/v1/validation" in out
    assert fixture.flushes.count == 1
