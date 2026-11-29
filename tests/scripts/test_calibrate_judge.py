"""calibrate_judge: the factual judge is calibrated at the prompt version locked in code."""

from dataclasses import dataclass, field

import pytest

from scripts.calibrate_judge import SetupError, fetch_judge_prompt, parse_args
from simone.config import JUDGE_TRUE_PROMPT_VERSION
from simone.pipeline.prompt_store import FetchedPrompt, PromptUnavailableError


@dataclass
class FakePromptSource:
    error: PromptUnavailableError | None = None
    asked: list[tuple[str, int | None]] = field(default_factory=list)

    def get(self, name: str) -> FetchedPrompt:
        self.asked.append((name, None))
        return FetchedPrompt(name=name, version=99, text="production text")

    def get_version(self, name: str, version: int) -> FetchedPrompt:
        self.asked.append((name, version))
        if self.error is not None:
            raise self.error
        return FetchedPrompt(name=name, version=version, text=f"v{version}")


def test_the_locked_version_is_the_default() -> None:
    args = parse_args(["factual-accuracy", "--split", "dev", "--name", "n"])
    assert args.prompt_version == JUDGE_TRUE_PROMPT_VERSION


def test_a_candidate_version_can_be_named() -> None:
    args = parse_args(
        ["factual-accuracy", "--split", "dev", "--name", "n", "--prompt-version", "2"]
    )
    assert args.prompt_version == 2


def test_a_version_below_1_is_refused() -> None:
    with pytest.raises(SystemExit):
        parse_args(["factual-accuracy", "--split", "dev", "--name", "n", "--prompt-version", "0"])


def test_the_judge_prompt_is_fetched_by_version_never_by_label() -> None:
    source = FakePromptSource()
    prompt = fetch_judge_prompt(source, 3)
    assert (prompt.version, prompt.text) == (3, "v3")
    assert source.asked == [("simone/judge-true", 3)]


def test_a_missing_version_is_a_setup_problem() -> None:
    source = FakePromptSource(
        error=PromptUnavailableError("simone/judge-true", "NotFoundError 404")
    )
    with pytest.raises(SetupError, match="NotFoundError 404"):
        fetch_judge_prompt(source, 7)
