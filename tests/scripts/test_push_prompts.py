"""The push_prompts command: what it pushes, what it prints, exit codes. No network, no git."""

import subprocess
from pathlib import Path

import pytest

from scripts.push_prompts import PROMPTS_FOLDER, git_commit_message, main
from simone.config import ConfigError
from simone.prompt_sync import PromptSyncClient
from tests.test_prompt_sync import FakeLangfuse, make_agent_folder, write

REPO_ROOT = Path(__file__).resolve().parents[2]


def folder_with(tmp_path: Path) -> Path:
    return write(tmp_path, {"extract.md": "new extract", "reflect.md": "reflect text"})


def run(tmp_path: Path, client: FakeLangfuse, message: str = "abc1234") -> tuple[int, FakeLangfuse]:
    def factory() -> PromptSyncClient:
        return client

    code = main([], folder=folder_with(tmp_path), client_factory=factory, message=lambda: message)
    return code, client


def test_the_default_folder_is_prompts_at_the_repository_root() -> None:
    assert PROMPTS_FOLDER == REPO_ROOT / "prompts"


def test_pushes_changed_prompts_and_prints_one_line_each(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    client = FakeLangfuse(live={"simone/reflect": (1, "reflect text")})

    code, _ = run(tmp_path, client)

    assert code == 0
    assert capsys.readouterr().out.splitlines() == [
        "simone/extract: pushed v1",
        "simone/reflect: unchanged v1",
    ]
    assert [(c.name, c.commit_message) for c in client.created] == [("simone/extract", "abc1234")]


def test_pushes_the_prompts_of_every_agent(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    prompts_folder = write(tmp_path, {"extract.md": "extract text"})
    write(make_agent_folder(prompts_folder, "scriptwriter"), {"write_script.md": "script text"})
    client = FakeLangfuse(live={"simone/extract": (4, "extract text")})

    def factory() -> PromptSyncClient:
        return client

    exit_code = main([], folder=prompts_folder, client_factory=factory, message=lambda: "m")

    assert exit_code == 0
    assert capsys.readouterr().out.splitlines() == [
        "scriptwriter/write_script: pushed v1",
        "simone/extract: unchanged v4",
    ]
    assert [created.name for created in client.created] == ["scriptwriter/write_script"]


@pytest.mark.parametrize(
    "client",
    [
        FakeLangfuse(get_error=ConnectionError("refused")),
        FakeLangfuse(create_error=ConnectionError("refused")),
        FakeLangfuse(store_as="mangled"),
    ],
)
def test_any_failure_exits_2_with_a_plain_message(
    tmp_path: Path, client: FakeLangfuse, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _ = run(tmp_path, client)
    assert code == 2
    assert "Push failed" in capsys.readouterr().out


def test_missing_settings_exit_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def factory() -> PromptSyncClient:
        raise ConfigError("missing required environment variable LANGFUSE_SECRET_KEY")

    code = main([], folder=folder_with(tmp_path), client_factory=factory, message=lambda: "m")
    assert code == 2
    assert "LANGFUSE_SECRET_KEY" in capsys.readouterr().out


def test_an_empty_folder_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def factory() -> PromptSyncClient:
        return FakeLangfuse()

    assert main([], folder=tmp_path, client_factory=factory, message=lambda: "m") == 2
    assert "no prompt files" in capsys.readouterr().out


# commit message


class FakeGit:
    def __init__(self, outputs: dict[str, str], error: Exception | None = None) -> None:
        self.outputs = outputs
        self.error = error

    def __call__(self, args: list[str]) -> str:
        if self.error is not None:
            raise self.error
        return self.outputs[" ".join(args)]


def test_commit_message_is_the_short_head() -> None:
    git = FakeGit({"rev-parse --short HEAD": "abc1234\n", "status --porcelain": ""})
    assert git_commit_message(git) == "abc1234"


def test_commit_message_notes_uncommitted_changes() -> None:
    git = FakeGit(
        {"rev-parse --short HEAD": "abc1234\n", "status --porcelain": " M prompts/x.md\n"}
    )
    assert git_commit_message(git) == "abc1234 (uncommitted changes)"


@pytest.mark.parametrize(
    "error",
    [FileNotFoundError("git"), subprocess.CalledProcessError(128, ["git"])],
)
def test_commit_message_without_git_is_manual_push(error: Exception) -> None:
    assert git_commit_message(FakeGit({}, error=error)) == "manual push"


def never_connect() -> PromptSyncClient:
    raise AssertionError("arguments must be checked before connecting")


def test_help_exits_0_without_pushing(tmp_path: Path) -> None:
    assert main(["--help"], folder=folder_with(tmp_path), client_factory=never_connect) == 0


def test_unknown_arguments_exit_1_without_pushing(tmp_path: Path) -> None:
    assert main(["--dry"], folder=folder_with(tmp_path), client_factory=never_connect) == 1
