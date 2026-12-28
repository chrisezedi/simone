"""The run_experiment command: arguments, exit codes and what it prints. No network."""

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import pytest

from core.config import ConfigError
from scripts.run_experiment import Setup, StartupError, default_name, main
from tests.evals.test_experiment import FakeBriefs, FakeLangfuse, dataset_item, langfuse_with
from tests.test_prompt_sync import FakeLangfuse as FakePromptLangfuse
from tests.test_prompt_sync import make_agent_folder, write

LOCAL_PROMPTS = {"extract.md": "extract text", "reflect.md": "reflect text"}
IN_SYNC = {"simone/extract": (2, "extract text"), "simone/reflect": (1, "reflect text")}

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
    prompts: FakePromptLangfuse = field(default_factory=lambda: FakePromptLangfuse(live=IN_SYNC))
    built: int = 0
    use_local_prompts: bool = False

    def setup(self) -> Setup:
        self.built += 1
        return Setup(
            deps=self.briefs.deps(),
            langfuse=self.langfuse,
            prompts=self.prompts,
            max_concurrency=2,
            flush=self.flushes.flush,
            use_local_prompts=self.use_local_prompts,
        )


@pytest.fixture(autouse=True)
def prompts_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Every run reads its prompt files from a temporary folder, never the repository's."""
    folder = write(tmp_path, LOCAL_PROMPTS)
    monkeypatch.setattr("scripts.run_experiment.PROMPTS_FOLDER", folder)
    return folder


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
    "argv",
    [[], ["prod"], ["stress"], ["dev", "extra"], ["dev", "--name"], ["dev", "--name", "  "]],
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
    ("choice", "expected_dataset_name"),
    [
        ("dev", "simone/v1/dev"),
        ("validation", "simone/v1/validation"),
        ("heldout", "simone/v1/heldout"),
        ("stress-test", "simone/scriptwriter-stress-test"),
    ],
)
def test_each_choice_runs_on_its_own_dataset(choice: str, expected_dataset_name: str) -> None:
    langfuse, _ = langfuse_with(
        dataset_item({"topic": "why we procrastinate"}), dataset_name=expected_dataset_name
    )
    fixture = Fixture(langfuse=langfuse)

    assert main([choice, "--name", "round-1"], setup=fixture.setup, now=lambda: NOW) == 0
    assert fixture.langfuse.asked == [expected_dataset_name]
    assert fixture.langfuse.datasets[expected_dataset_name].calls[0]["name"] == "round-1"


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


# The prompt guard: local prompt files must match Langfuse production before anything runs.


def test_a_prompt_that_differs_from_langfuse_stops_the_run(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fixture = two_topics()
    fixture.prompts = FakePromptLangfuse(live={"simone/reflect": (1, "reflect text")})

    assert main(["dev"], setup=fixture.setup, now=lambda: NOW) == 2

    out = capsys.readouterr().out
    assert "simone/extract" in out
    assert "simone/reflect" not in out
    assert "Upload them from main with `uv run python -m scripts.push_prompts`" in out
    assert "SIMONE_USE_LOCAL_PROMPTS=true" in out
    assert fixture.prompts.created == []
    assert fixture.langfuse.asked == []  # the dataset is never fetched
    assert fixture.briefs.created == []


def test_a_changed_prompt_text_stops_the_run(capsys: pytest.CaptureFixture[str]) -> None:
    fixture = two_topics()
    fixture.prompts = FakePromptLangfuse(live={**IN_SYNC, "simone/reflect": (1, "older text")})

    assert main(["dev"], setup=fixture.setup, now=lambda: NOW) == 2
    assert "simone/reflect" in capsys.readouterr().out
    assert fixture.langfuse.asked == []


def test_langfuse_failing_during_the_prompt_check_exits_2(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fixture = two_topics()
    fixture.prompts = FakePromptLangfuse(get_error=ConnectionError("refused"))

    assert main(["dev"], setup=fixture.setup, now=lambda: NOW) == 2
    assert "Couldn't start: could not compare prompts with Langfuse" in capsys.readouterr().out
    assert fixture.langfuse.asked == []


def test_the_prompt_check_reads_the_default_prompts_folder(
    prompts_folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (prompts_folder / "revise.md").write_text("not in langfuse", encoding="utf-8")
    fixture = two_topics()

    assert main(["dev"], setup=fixture.setup, now=lambda: NOW) == 2
    assert "simone/revise" in capsys.readouterr().out


def test_an_unpushed_scriptwriter_prompt_does_not_stop_a_simone_run(
    prompts_folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(make_agent_folder(prompts_folder, "scriptwriter"), {"write_script.md": "not in langfuse"})
    fixture = two_topics()

    assert main(["dev"], setup=fixture.setup, now=lambda: NOW) == 0
    assert "scriptwriter" not in capsys.readouterr().out
    assert fixture.langfuse.asked == ["simone/v1/dev"]


def test_an_empty_scriptwriter_folder_does_not_stop_a_simone_run(prompts_folder: Path) -> None:
    make_agent_folder(prompts_folder, "scriptwriter")
    fixture = two_topics()

    assert main(["dev"], setup=fixture.setup, now=lambda: NOW) == 0


def test_with_local_prompts_the_edited_files_run_and_the_run_says_so(
    prompts_folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (prompts_folder / "reflect.md").write_text("an edit on a branch", encoding="utf-8")
    fixture = two_topics()
    fixture.use_local_prompts = True

    exit_code = main(
        ["dev"], setup=fixture.setup, now=lambda: NOW, describe_git_commit=lambda: "abc1234"
    )

    assert exit_code == 0
    assert "Running on the local prompt files (commit abc1234)." in capsys.readouterr().out
    metadata = fixture.langfuse.datasets["simone/v1/dev"].calls[0]["metadata"]
    assert isinstance(metadata, dict)
    assert metadata["dataset"] == "simone/v1/dev"
    assert metadata["prompt_source"] == "local files"
    assert metadata["git_commit"] == "abc1234"
    assert metadata["prompt_fingerprint"]
    assert fixture.prompts.fetches == []
    assert fixture.prompts.created == []
