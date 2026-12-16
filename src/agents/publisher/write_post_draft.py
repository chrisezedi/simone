"""Write one post draft: a title and a description for a finished video.

Where it sits in the flow: brief + script → model input → **draft** → clean-up → number check
→ (at most one rewrite) → title, description and the numbers still to check.

Follows ``scriptwriter/write_script.py``: one model call with the prompt and the material. The
code then cleans the draft up and checks that every number in it appears in the material. When
one doesn't, the model gets one rewrite, shown the first draft and the numbers to fix. If the
rewrite still misses a number, it is the draft shown, and its numbers are listed for the owner
to check. If the rewrite call fails, the first draft is shown with its numbers listed.

Only when the first call fails (there is no draft at all) does the client's ``LLMCallError``
come through, for the job to turn into a plain-words failure reason.
"""

import logging
from dataclasses import dataclass
from typing import Protocol

from pydantic import BaseModel

from agents.publisher.post_draft_clean_up import clean_post_description, clean_post_title
from agents.publisher.post_draft_form import PostDraftForm
from agents.publisher.post_draft_input import (
    build_post_draft_input,
    build_rewrite_input,
    list_texts_numbers_may_come_from,
)
from agents.publisher.post_draft_number_check import find_numbers_missing_from_material
from agents.research.pipeline.schemas import GatedBrief
from core.llm.errors import LLMCallError, StepName
from core.prompt_store import FetchedPrompt

logger = logging.getLogger(__name__)

WRITE_POST_PROMPT_NAME = "publisher/write_post"


class PostWriterLLMClient(Protocol):
    """The one method of Simone's ``LLMClient`` the post writer uses (tests pass a fake)."""

    def structured[T: BaseModel](
        self, step: StepName, *, system: str, user: str, schema: type[T]
    ) -> T: ...


@dataclass(frozen=True)
class WrittenPostDraft:
    """A cleaned-up draft, and the numbers in it that the material doesn't contain."""

    title: str
    description: str
    numbers_to_check: list[str]


def write_post_draft(
    gated_brief: GatedBrief,
    script_narration: str,
    *,
    llm_client: PostWriterLLMClient,
    prompt: FetchedPrompt,
    credits_line: str | None,
) -> WrittenPostDraft:
    """Write the title and description for one video.

    ``credits_line`` is only used to leave it room in the description's 5,000 characters.
    Lets ``LLMCallError`` through only when the first call fails.
    """
    material_input = build_post_draft_input(gated_brief, script_narration)
    material_texts = list_texts_numbers_may_come_from(gated_brief, script_narration)
    first_form = llm_client.structured(
        "write_post", system=prompt.text, user=material_input, schema=PostDraftForm
    )
    first_draft = _clean_and_check(first_form, material_texts, credits_line)
    if not first_draft.numbers_to_check:
        return first_draft
    rewrite_input = build_rewrite_input(material_input, first_form, first_draft.numbers_to_check)
    try:
        rewritten_form = llm_client.structured(
            "write_post", system=prompt.text, user=rewrite_input, schema=PostDraftForm
        )
    except LLMCallError as error:
        logger.warning(
            "The post rewrite failed (%s); keeping the first draft.", error.error_detail()
        )
        return first_draft
    return _clean_and_check(rewritten_form, material_texts, credits_line)


def _clean_and_check(
    form: PostDraftForm, material_texts: list[str], credits_line: str | None
) -> WrittenPostDraft:
    """Clean the model's draft up, then list its numbers that the material lacks."""
    title = clean_post_title(form.title)
    description = clean_post_description(form.description, credits_line=credits_line)
    missing_numbers = find_numbers_missing_from_material(f"{title}\n{description}", material_texts)
    return WrittenPostDraft(title=title, description=description, numbers_to_check=missing_numbers)
