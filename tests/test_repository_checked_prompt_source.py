"""With Langfuse on, the app only runs a prompt whose ``production`` text is the repository's."""

from pathlib import Path

import pytest
from langfuse.api.core.api_error import ApiError

from core.config import load_settings
from core.prompt_source_choice import choose_prompt_source
from core.prompt_store import (
    PROMPT_DIFFERS_REASON,
    PromptDiffersFromRepositoryError,
    PromptSource,
    PromptUnavailableError,
    reason_for_the_card,
)
from tests.local_prompt_mode import ENVIRON_WITHOUT_LANGFUSE
from tests.test_prompt_sync import FakeLangfuse

LANGFUSE_ON = {
    **ENVIRON_WITHOUT_LANGFUSE,
    "SIMONE_USE_LOCAL_PROMPTS": "false",
    "LANGFUSE_PUBLIC_KEY": "pk",
    "LANGFUSE_SECRET_KEY": "sk",
    "LANGFUSE_BASE_URL": "https://cloud.langfuse.com",
}


def source_for(tmp_path: Path, langfuse: FakeLangfuse) -> PromptSource:
    (tmp_path / "reflect.md").write_bytes(b"Review.\n")
    return choose_prompt_source(load_settings(LANGFUSE_ON), langfuse, prompts_folder=tmp_path)


def test_a_matching_prompt_is_langfuses_production_version(tmp_path: Path) -> None:
    langfuse = FakeLangfuse(live={"simone/reflect": (4, "Review.\n")})
    fetched = source_for(tmp_path, langfuse).get("simone/reflect")
    assert (fetched.version, fetched.text) == (4, "Review.\n")
    assert langfuse.fetches == [("simone/reflect", "production", "text", 0)]


@pytest.mark.parametrize(
    "live",
    [{"simone/reflect": (4, "Review.")}, {}],  # one newline short; not uploaded at all
    ids=["different", "missing"],
)
def test_a_prompt_that_isnt_the_repositorys_is_unavailable_and_says_what_to_do(
    tmp_path: Path, live: dict[str, tuple[int, str]]
) -> None:
    source = source_for(tmp_path, FakeLangfuse(live=live))
    with pytest.raises(PromptDiffersFromRepositoryError) as caught:
        source.get("simone/reflect")
    detail = caught.value.error_detail()
    assert (
        detail
        == f"prompts: Langfuse differs from prompts/: simone/reflect. {PROMPT_DIFFERS_REASON}"
    )
    assert "uv run python -m scripts.push_prompts" in PROMPT_DIFFERS_REASON
    assert "restart" in PROMPT_DIFFERS_REASON
    assert reason_for_the_card(caught.value, "Couldn't be read") == PROMPT_DIFFERS_REASON


def test_the_files_are_read_once_when_the_source_is_built(tmp_path: Path) -> None:
    source = source_for(tmp_path, FakeLangfuse(live={"simone/reflect": (4, "Review.\n")}))
    (tmp_path / "reflect.md").write_text("Edited after startup.")
    assert source.get("simone/reflect").text == "Review.\n"


def test_langfuse_being_down_is_not_reported_as_a_difference(tmp_path: Path) -> None:
    refused_key = ApiError(status_code=401)  # not a passing failure, so it isn't tried again
    source = source_for(tmp_path, FakeLangfuse(get_error=refused_key))
    with pytest.raises(PromptUnavailableError) as caught:
        source.get("simone/reflect")
    assert not isinstance(caught.value, PromptDiffersFromRepositoryError)
    assert reason_for_the_card(caught.value, "Couldn't be read") == "Couldn't be read"
