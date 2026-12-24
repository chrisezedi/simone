"""The shortlist of photos worth looking at closely, when a search finds many.

Where it sits in the flow: search → **shortlist** → download → pick (``photo_picking``).

A good photo can be anywhere in the search results, and downloading them all would take too long
(Wikimedia asks for one request at a time). So Opus first reads every result's Commons title and
description and keeps the most promising. The first few results are always kept as well, because
some good photos have titles that say nothing.

It is a help, not a must: when Opus can't answer, the first results are used, as they come.
"""

import json
import logging
from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict, Field

from agents.video.cards.photo_picking import (
    MOST_CANDIDATES,
    MOST_DESCRIPTION_CHARACTERS,
    PhotoPicker,
)
from agents.video.video_cost_ledger import CostLedger, worst_case_call_cost_usd
from agents.video.wikimedia_client import CommonsFile
from core.config import VIDEO_OPUS_PRICE
from core.costs import metered
from core.llm.client import MAX_TOKENS, StructuredResult
from core.llm.errors import LLMCallError, StepName
from core.prompt_store import FetchedPrompt

__all__ = [
    "SHORTLIST_PHOTOS_PROMPT_NAME",
    "SHORTLIST_PHOTOS_STEP",
    "PhotoShortlist",
    "shortlist_photos",
]

logger = logging.getLogger(__name__)

SHORTLIST_PHOTOS_PROMPT_NAME = "video/shortlist_photos"
SHORTLIST_PHOTOS_STEP: StepName = "video_shortlist_photos"
# Kept whatever their titles say: a photo called "DSC_0042" can still be the best one.
FIRST_RESULTS_ALWAYS_KEPT = 3


class PhotoShortlist(BaseModel):
    """Opus's answer: the photos to look at closely."""

    model_config = ConfigDict(extra="forbid")

    keep: list[int] = Field(
        description="The numbers of the photos to look at closely, the most promising first, "
        "10 at most; empty when none fits."
    )


def shortlist_photos(
    files: Sequence[CommonsFile],
    *,
    topic: str,
    lines: Sequence[str],
    photo_search: str,
    picker: PhotoPicker,
    prompt: FetchedPrompt,
    ledger: CostLedger,
    cost_limit_usd: float,
) -> list[CommonsFile]:
    """At most ``MOST_CANDIDATES`` of ``files``, the most promising first. Asks Opus only when
    there are more. Raises ``CostLimitReachedError`` before a call that could go past the
    limit."""
    if len(files) <= MOST_CANDIDATES:
        return list(files)
    request = _shortlist_request(files, topic=topic, lines=lines, photo_search=photo_search)
    ledger.make_sure_there_is_room_for(
        worst_case_usd=worst_case_call_cost_usd(
            prompt_characters=len(prompt.text) + len(request),
            max_tokens=MAX_TOKENS[SHORTLIST_PHOTOS_STEP],
            price=VIDEO_OPUS_PRICE,
        ),
        limit_usd=cost_limit_usd,
    )
    answer: StructuredResult[PhotoShortlist] | None = None
    with metered() as meter:
        try:
            answer = picker.structured_with_usage(
                SHORTLIST_PHOTOS_STEP, system=prompt.text, user=request, schema=PhotoShortlist
            )
        except LLMCallError as error:
            logger.warning("no shortlist (%s); using the first results", error.kind)
    spent = meter.summary()["llm"]
    if spent:
        ledger.add_claude_spend(
            "making_pictures",
            answer.usage.model if answer else None,
            total_usd=spent,
            is_byok=answer.usage.is_byok if answer else None,
        )
    if answer is None:
        return list(files[:MOST_CANDIDATES])
    return [files[number] for number in _numbers_to_look_at(answer.value.keep, len(files))]


def _numbers_to_look_at(kept: Sequence[int], photo_count: int) -> list[int]:
    """The kept numbers that exist, once each, with room left for the first few results."""
    chosen = [number for number in dict.fromkeys(kept) if 0 <= number < photo_count]
    chosen = chosen[:MOST_CANDIDATES]
    first_results = [n for n in range(FIRST_RESULTS_ALWAYS_KEPT) if n not in chosen]
    return [*chosen[: MOST_CANDIDATES - len(first_results)], *first_results]


def _shortlist_request(
    files: Sequence[CommonsFile], *, topic: str, lines: Sequence[str], photo_search: str
) -> str:
    listed = [
        {
            "number": number,
            "title": file.title.removeprefix("File:"),
            "description": file.description[:MOST_DESCRIPTION_CHARACTERS],
        }
        for number, file in enumerate(files)
    ]
    return (
        f"<topic>\n{topic}\n</topic>\n\n"
        f"<line>\n{' '.join(line.strip() for line in lines)}\n</line>\n\n"
        f"<card_should_show>\n{photo_search}\n</card_should_show>\n\n"
        f"<photos>\n{json.dumps(listed, ensure_ascii=False, indent=2)}\n</photos>"
    )
