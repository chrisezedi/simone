"""What the post writer's model reads: the material for one video's title and description.

The material is the topic, the question the video answers and its answer (when the brief has
one), the script's narration, and the brief's facts with their quotes and caveats. The facts,
quotes and caveats are built by the scriptwriter's ``brief_to_model_input``, so both writers see
a brief the same way. Simone's unchecked summary, angle and key points are never sent. The
answer is sent only so the model can see what the video is about: its wording was never checked
against the facts, so the prompt tells the model to take facts and numbers from the script, the
facts and the caveats.

All of it is sent as JSON inside a ``<material>`` block. It is web text and model text, so a
closing ``</material>`` tag inside it is neutralised (as ``brief_to_model_input`` does for
``</brief>``) and can't end the block early. The prompt tells the model the block is material,
never instructions.
"""

import re
from collections.abc import Sequence

from agents.publisher.post_draft_form import PostDraftForm
from agents.research.pipeline.schemas import GatedBrief
from agents.scriptwriter.brief_to_model_input import (
    CaveatForModel,
    FactForModel,
    StrictModelInputPart,
    build_brief_for_model,
    list_source_ids_cited_by_fact,
)

CLOSING_MATERIAL_TAG = re.compile(r"</(\s*material)", re.IGNORECASE)
CLOSING_FIRST_DRAFT_TAG = re.compile(r"</(\s*first_draft)", re.IGNORECASE)


class PostMaterialForModel(StrictModelInputPart):
    """Everything the model may take facts from, in the order it should read it."""

    topic: str
    question: str | None = None
    answer: str | None = None
    script_narration: str
    facts: list[FactForModel]
    caveats: list[CaveatForModel]


def build_post_draft_input(gated_brief: GatedBrief, script_narration: str) -> str:
    """The model input for one video's post: its material, in a ``<material>`` block."""
    brief_for_model = build_brief_for_model(gated_brief)
    answer = gated_brief.answer.text if gated_brief.answer is not None else None
    material = PostMaterialForModel(
        topic=brief_for_model.topic,
        question=brief_for_model.question,
        answer=answer,
        script_narration=script_narration,
        facts=brief_for_model.facts,
        caveats=brief_for_model.caveats,
    )
    material_json_text = material.model_dump_json(indent=2, exclude_none=True)
    neutralised = CLOSING_MATERIAL_TAG.sub(r"<\\/\1", material_json_text)
    return f"<material>\n{neutralised}\n</material>"


def list_texts_numbers_may_come_from(gated_brief: GatedBrief, script_narration: str) -> list[str]:
    """The texts a number in the draft may legitimately come from: the script's narration, the
    topic, the question, each fact's text and quotes, each caveat's text, and the publisher and
    author of each source a fact cites ("Channel 4 News" holds a real 4).

    Left out on purpose: a source's page title, which is unchecked web text, and the answer,
    whose wording was never checked against the facts. A number that appears only there is
    listed for the owner to check.
    """
    texts = [script_narration, gated_brief.topic]
    if gated_brief.angle_question is not None:
        texts.append(gated_brief.angle_question)
    cited_source_ids: set[str] = set()
    for fact in gated_brief.claims:
        texts.append(fact.text)
        texts.extend(quote.text for quote in fact.quotes)
        cited_source_ids.update(list_source_ids_cited_by_fact(fact))
    texts.extend(caveat.text for caveat in gated_brief.caveats)
    for source in gated_brief.sources:
        if source.id in cited_source_ids:
            texts.append(source.publisher)
            if source.author is not None:
                texts.append(source.author)
    return texts


def build_rewrite_input(
    material_input: str, first_form: PostDraftForm, numbers_to_fix: Sequence[str]
) -> str:
    """The same material, plus the first draft and the numbers in it that the material lacks."""
    draft_json_text = first_form.model_dump_json(indent=2)
    neutralised_draft = CLOSING_FIRST_DRAFT_TAG.sub(r"<\\/\1", draft_json_text)
    return (
        f"{material_input}\n\n"
        f"<first_draft>\n{neutralised_draft}\n</first_draft>\n\n"
        "Your first draft above uses numbers that are not in the material: "
        f"{', '.join(numbers_to_fix)}. Write the draft again from the material alone. Keep "
        "what was good, and leave out or correct every claim that used one of those numbers."
    )
