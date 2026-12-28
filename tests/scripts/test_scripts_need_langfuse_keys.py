"""Commands that work through Langfuse say which key is missing when local prompts left it out."""

from collections.abc import Callable
from types import ModuleType

import pytest

from core.config import JUDGE_PINS, ConfigError, Settings, load_settings
from scripts import (
    build_scriptwriter_grading_pack,
    build_scriptwriter_judge_test_set,
    build_scriptwriter_review_page,
    create_scriptwriter_dataset_v2,
    create_scriptwriter_grading_queue,
    create_scriptwriter_stress_dataset,
    run_experiment,
    run_scriptwriter,
    run_scriptwriter_experiment,
    show_scriptwriter_answer_key,
    test_scriptwriter_judge,
    upload_scriptwriter_stress_topics,
)
from tests.local_prompt_mode import ENVIRON_WITHOUT_LANGFUSE

# Each command's way of building its real clients, which starts from the settings.
CONNECT_CALLS: list[tuple[ModuleType, Callable[[], object]]] = [
    (module, module.connect_to_langfuse)
    for module in (
        build_scriptwriter_grading_pack,
        build_scriptwriter_judge_test_set,
        build_scriptwriter_review_page,
        create_scriptwriter_dataset_v2,
        create_scriptwriter_grading_queue,
        show_scriptwriter_answer_key,
        upload_scriptwriter_stress_topics,
    )
] + [
    (create_scriptwriter_stress_dataset, create_scriptwriter_stress_dataset.connect_for_real),
    (run_experiment, run_experiment.real_setup),
    (run_scriptwriter, run_scriptwriter.connect_to_services),
    (run_scriptwriter_experiment, run_scriptwriter_experiment.connect_to_services),
    (test_scriptwriter_judge, lambda: test_scriptwriter_judge.connect_to_services(JUDGE_PINS)),
]


@pytest.mark.parametrize(
    ("module", "connect"), CONNECT_CALLS, ids=[module.__name__ for module, _ in CONNECT_CALLS]
)
def test_a_command_names_the_missing_langfuse_key_before_doing_anything(
    module: ModuleType, connect: Callable[[], object], monkeypatch: pytest.MonkeyPatch
) -> None:
    def load_settings_without_langfuse() -> Settings:
        return load_settings(ENVIRON_WITHOUT_LANGFUSE)

    monkeypatch.setattr(module, "load_settings_from_env", load_settings_without_langfuse)
    with pytest.raises(ConfigError, match="LANGFUSE_PUBLIC_KEY"):
        connect()
