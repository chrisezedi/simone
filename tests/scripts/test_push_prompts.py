"""The push_prompts command: what it pushes, what it prints, exit codes. No network, no git."""

import subprocess
from pathlib import Path

import pytest

from core.config import ConfigError
from core.prompt_sync import PromptSyncClient
from scripts.push_prompts import PROMPTS_FOLDER, describe_current_git_commit, main
from tests.test_prompt_sync import FakeLangfuse, make_agent_folder, write

REPO_ROOT = Path(__file__).resolve().parents[2]


class FakeGit:
    def __init__(self, outputs: dict[str, str], error: Exception | None = None) -> None:
        self.outputs = outputs
        self.error = error
        self.commands: list[str] = []

    def __call__(self, args: list[str]) -> str:
        self.commands.append(" ".join(args))
        if self.error is not None:
            raise self.error
        output = self.outputs.get(" ".join(args))
        if output is None:  # a command this repository state can't answer
            raise subprocess.CalledProcessError(128, ["git", *args])
        return output


BRANCH = "rev-parse --abbrev-ref HEAD"
STATUS = "status --porcelain --untracked-files=normal"
# A clean main that matches a freshly fetched origin/main.
MERGED = {
    BRANCH: "main\n",
    STATUS: "",
    "remote": "origin\n",
    "fetch origin main": "",
    "rev-parse HEAD": "abc1234def\n",
    "rev-parse FETCH_HEAD": "abc1234def\n",
}


def folder_with(tmp_path: Path) -> Path:
    return write(tmp_path, {"extract.md": "new extract", "reflect.md": "reflect text"})


def run(tmp_path: Path, client: FakeLangfuse, message: str = "abc1234") -> tuple[int, FakeLangfuse]:
    def factory() -> PromptSyncClient:
        return client

    code = main(
        [],
        folder=folder_with(tmp_path),
        client_factory=factory,
        message=lambda: message,
        git=FakeGit(MERGED),
    )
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

    exit_code = main(
        [], folder=prompts_folder, client_factory=factory, message=lambda: "m", git=FakeGit(MERGED)
    )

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
    assert "Upload failed" in capsys.readouterr().out


def test_missing_settings_exit_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def factory() -> PromptSyncClient:
        raise ConfigError("missing required environment variable LANGFUSE_SECRET_KEY")

    code = main(
        [],
        folder=folder_with(tmp_path),
        client_factory=factory,
        message=lambda: "m",
        git=FakeGit(MERGED),
    )
    assert code == 2
    assert "LANGFUSE_SECRET_KEY" in capsys.readouterr().out


def test_an_empty_folder_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def factory() -> PromptSyncClient:
        return FakeLangfuse()

    code = main(
        [], folder=tmp_path, client_factory=factory, message=lambda: "m", git=FakeGit(MERGED)
    )
    assert code == 2
    assert "no prompt files" in capsys.readouterr().out


# commit message


def test_commit_message_is_the_short_head() -> None:
    git = FakeGit({"rev-parse --short HEAD": "abc1234\n", "status --porcelain": ""})
    assert describe_current_git_commit(git) == "abc1234"


def test_commit_message_notes_uncommitted_changes() -> None:
    git = FakeGit(
        {"rev-parse --short HEAD": "abc1234\n", "status --porcelain": " M prompts/x.md\n"}
    )
    assert describe_current_git_commit(git) == "abc1234 (uncommitted changes)"


@pytest.mark.parametrize(
    "error",
    [FileNotFoundError("git"), subprocess.CalledProcessError(128, ["git"])],
)
def test_commit_message_without_git_says_the_commit_is_unknown(error: Exception) -> None:
    assert describe_current_git_commit(FakeGit({}, error=error)) == "unknown commit"


def never_connect() -> PromptSyncClient:
    raise AssertionError("arguments must be checked before connecting")


# only what is merged is uploaded


def push_with_git(tmp_path: Path, git: FakeGit) -> int:
    return main(
        [], folder=folder_with(tmp_path), client_factory=never_connect, message=lambda: "m", git=git
    )


@pytest.mark.parametrize(
    ("changed", "why"),
    [
        ({BRANCH: "feat/x\n"}, "you are on feat/x, not main."),
        ({STATUS: " M prompts/reflect.md\n"}, "there are uncommitted changes."),
        ({STATUS: "?? prompts/new.md\n"}, "there are uncommitted changes."),
        ({"rev-parse FETCH_HEAD": "fff0000\n"}, "your main isn't the same as origin/main."),
    ],
    ids=["other-branch", "edited", "new-file", "not-origins-main"],
)
def test_only_merged_prompts_are_uploaded(
    tmp_path: Path, changed: dict[str, str], why: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert push_with_git(tmp_path, FakeGit({**MERGED, **changed})) == 2
    assert capsys.readouterr().out.splitlines() == [
        f"Nothing was uploaded: {why}",
        "Prompts are uploaded from main, after your change is merged.",
        "To try an edited prompt on a branch, set SIMONE_USE_LOCAL_PROMPTS=true.",
    ]


@pytest.mark.parametrize("unanswered", [BRANCH, STATUS, "remote", "fetch origin main"])
def test_when_git_cant_be_checked_nothing_is_uploaded(
    tmp_path: Path, unanswered: str, capsys: pytest.CaptureFixture[str]
) -> None:
    outputs = {command: output for command, output in MERGED.items() if command != unanswered}
    assert push_with_git(tmp_path, FakeGit(outputs)) == 2
    assert "Nothing was uploaded: git couldn't check" in capsys.readouterr().out


def test_origin_main_is_fetched_before_it_is_compared(tmp_path: Path) -> None:
    git = FakeGit(MERGED)
    code = main(
        [],
        folder=folder_with(tmp_path),
        client_factory=lambda: FakeLangfuse(),
        message=lambda: "m",
        git=git,
    )
    assert code == 0
    assert git.commands.index("fetch origin main") < git.commands.index("rev-parse FETCH_HEAD")


def test_without_a_remote_called_origin_a_clean_main_uploads(tmp_path: Path) -> None:
    git = FakeGit({BRANCH: "main\n", STATUS: "", "remote": "backup\n"})
    code = main(
        [],
        folder=folder_with(tmp_path),
        client_factory=lambda: FakeLangfuse(),
        message=lambda: "m",
        git=git,
    )
    assert code == 0
    assert "fetch origin main" not in git.commands


def test_help_exits_0_without_pushing(tmp_path: Path) -> None:
    assert main(["--help"], folder=folder_with(tmp_path), client_factory=never_connect) == 0


def test_unknown_arguments_exit_1_without_pushing(tmp_path: Path) -> None:
    assert main(["--dry"], folder=folder_with(tmp_path), client_factory=never_connect) == 1
