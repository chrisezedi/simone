"""An editorial-stack video's credits: the ``credits.txt`` saved beside the video, and the same
credits as data for the board's panel.

Each real photo gets one line in the shape of the credit line shown under its card ("Place
label · Photo: creator · licence"), but with the creator's full name (the card shortens a long
one), then its Commons page and its licence page. Each AI image gets "<card headline> · AI image
(Seedream 5.5)". Then come the Wikimedia line (when a real photo is shown) and the voice line.
There is no music line: the card look has no music.

The data uses the stored credit entry shape (``video_outcome.CreditEntry``), which the board
reads with ``api/video_credits``: ``commons_photo``
with subject, media ("photo", or "video" when a clip is shown), title, creator, licence and
links, or ``ai_picture`` with subject and model, in
card order, then ``voice``.
"""

from collections.abc import Sequence

from agents.video.cards.card_pictures import NO_CREATOR, CardPicture
from agents.video.cards.card_plan import CardPlan
from agents.video.photo_credit import licence_name
from agents.video.video_outcome import CREDITS_FILE_NAME, CreditEntry
from core.config import AI_CLIP_MODEL_NAMES, SEEDREAM_MODEL_NAMES

__all__ = ["CREDITS_FILE_NAME", "card_credit_entries", "card_credits_text"]

WIKIMEDIA_LINE = "Photos from Wikimedia Commons."
WIKIMEDIA_VIDEOS_LINE = "Photos and videos from Wikimedia Commons."
# Pexels' API rules: show a prominent link to Pexels, and credit the creator (each line does).
PEXELS_LINE = "Videos provided by Pexels (https://www.pexels.com)."


def _shown_photos(pictures: Sequence[CardPicture]) -> list[CardPicture]:
    """The pictures that put a real photo on screen (a text card has none to credit)."""
    return [p for p in pictures if p.file is not None and p.credit is not None]


def _shown_pictures(pictures: Sequence[CardPicture]) -> list[CardPicture]:
    """The pictures that put a real photo or an AI image on screen, in card order."""
    return [p for p in pictures if p.file is not None and (p.credit is not None or p.ai_model)]


def _model_name(model: str | None) -> str:
    """ "bytedance-seed/seedream-5-5" -> "Seedream 5.5", "google/veo-3.1-lite" -> "Veo 3.1
    Lite"; an unknown model keeps its id."""
    names = {**SEEDREAM_MODEL_NAMES, **AI_CLIP_MODEL_NAMES}
    return names.get(model or "", model or "an AI model")


def _headline_by_card(plan: CardPlan) -> dict[str, str]:
    return {card.id: card.headline for card in plan.cards}


def card_credit_entries(
    plan: CardPlan, pictures: Sequence[CardPicture], *, voice_name: str
) -> list[CreditEntry]:
    """The credits as data for the board's panel: each shown photo or AI image (its subject is
    its card's headline), then the voice."""
    headlines = _headline_by_card(plan)
    entries: list[CreditEntry] = []
    for picture in _shown_pictures(pictures):
        subject = headlines.get(picture.card_id, picture.card_id)
        if picture.stand_in:
            subject = picture.place_label  # the headline names something else
        credit = picture.credit
        if credit is None:
            entries.append(
                {
                    "kind": "ai_picture",
                    "subject": subject,
                    "version": None,
                    "model": _model_name(picture.ai_model),
                }
            )
            continue
        entries.append(
            {
                "kind": "commons_photo",
                "media": "video" if picture.clip_file else "photo",
                "subject": subject,
                "title": credit.title,
                "creator": credit.creator,
                "licence": licence_name(credit),
                "licence_url": credit.license_url,
                "source_page": credit.source_page,
            }
        )
    entries.append({"kind": "voice", "text": f"AI narration ({voice_name})"})
    return entries


def _photo_line(picture: CardPicture) -> str | None:
    """ "Place · Photo: creator · licence (page: <url>; licence: <url>)", never shortened."""
    credit = picture.credit
    if credit is None:
        return None
    creator = " ".join((credit.creator or NO_CREATOR).split())
    place = f"{picture.place_label} · " if picture.place_label else ""
    kind = "Video" if picture.clip_file else "Photo"
    line = f"{place}{kind}: {creator} · {licence_name(credit)}"
    links = [
        f"{label}: {url}"
        for label, url in (("page", credit.source_page), ("licence", credit.license_url))
        if url
    ]
    return f"{line} ({'; '.join(links)})" if links else line


def _ai_image_line(picture: CardPicture, headlines: dict[str, str]) -> str:
    """ "<card headline> · AI image (Seedream 5.5)", or "· AI video (Veo 3.1 Lite)" for a clip."""
    headline = headlines.get(picture.card_id, picture.card_id)
    kind = "AI video" if picture.clip_file else "AI image"
    return f"{headline} · {kind} ({_model_name(picture.ai_model)})"


def card_credits_text(
    topic: str, plan: CardPlan, pictures: Sequence[CardPicture], *, voice_name: str
) -> str:
    """What ``credits.txt`` says."""
    headlines = _headline_by_card(plan)
    lines = [f'Credits for "{topic}"', ""]
    picture_lines: list[str] = []
    for picture in _shown_pictures(pictures):
        line = _photo_line(picture) if picture.credit else _ai_image_line(picture, headlines)
        if line:
            picture_lines.append(line)
    if picture_lines:
        lines.extend([*picture_lines, ""])
        shown = _shown_photos(pictures)
        from_commons = [p for p in shown if p.credit is not None and p.credit.source != "pexels"]
        if from_commons:
            has_videos = any(p.clip_file for p in from_commons)
            lines.append(WIKIMEDIA_VIDEOS_LINE if has_videos else WIKIMEDIA_LINE)
        if any(p.credit is not None and p.credit.source == "pexels" for p in shown):
            lines.append(PEXELS_LINE)
    lines.append(f"Voice: AI narration ({voice_name}).")
    return "\n".join(lines) + "\n"
