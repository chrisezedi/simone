"""The credits line for a video's post, and whether the video shows any AI picture.

It works from the credit entries stored on the video's row (the shape is in
``agents/video/cards/card_credits.py``). Only CC BY pictures need the line: CC0, public domain
and Pexels pictures don't. The wording is the spec's: "Photos edited, credited on screen.
Licences: <one link per licence version used>", where "Photos" becomes "Videos" or "Photos and
videos" to match the CC BY pictures used.

A CC BY-SA picture asks for more: whoever makes something from it shares that under the same
licence. So a second line names the makers of the CC BY-SA pictures and says the video may be
shared under CC BY-SA 4.0 (the owner agreed to this, 2026-12-16). Pexels clips are left out of
that, as their licence doesn't let Simone pass them on.

The safe choice for an entry Simone can't read: it is never dropped silently. An entry is left
out only when it is clearly not CC BY (an AI picture, the voice, music, or a licence named CC0,
public domain or Pexels). An entry with no licence, a licence Simone doesn't know, or a kind it
doesn't know counts as a possible CC BY, because leaving out a required credit is worse than
adding a line that wasn't needed. It is covered by its licence link, else by its Commons page,
and when it has neither the line is still added, without links.
"""

import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

logger = logging.getLogger(__name__)

NO_CREDIT_NEEDED_LICENCE_WORDS = ("cc0", "public domain", "pexels")
# "PD" and "PDM" are the short names Commons gives to public-domain files. They count only as
# whole names or words: a licence that merely contains those letters is credited to be safe.
PUBLIC_DOMAIN_SHORT_NAME = re.compile(r"\bpdm?\b")
KINDS_THAT_NEED_NO_LICENCE_LINE = ("voice", "music")
SHARE_ALIKE_LICENCE_START = "cc by-sa"
SHARE_THE_VIDEO_UNDER = "CC BY-SA 4.0: https://creativecommons.org/licenses/by-sa/4.0/"
NO_NAMED_MAKER = "Wikimedia Commons contributors"
MOST_MAKER_CHARACTERS = 60  # some Commons pages give a whole paragraph as the maker


@dataclass(frozen=True)
class CreditsSummary:
    """What the review panel needs from the credits: the line (or None) and the AI flag."""

    credits_line: str | None
    has_ai_content: bool


def summarise_credits(credit_entries: Sequence[Mapping[str, object]]) -> CreditsSummary:
    """The credits line and whether any picture is an AI image or clip."""
    has_ai_content = any(entry.get("kind") == "ai_picture" for entry in credit_entries)
    needing_a_line = [entry for entry in credit_entries if _may_need_a_credits_line(entry)]
    return CreditsSummary(
        credits_line=_build_credits_line(
            needing_a_line, has_pexels_clips=any(_is_from_pexels(e) for e in credit_entries)
        ),
        has_ai_content=has_ai_content,
    )


def _text_or_none(entry: Mapping[str, object], key: str) -> str | None:
    """The entry's value for ``key`` when it is real text, else None."""
    value = entry.get(key)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _may_need_a_credits_line(entry: Mapping[str, object]) -> bool:
    """True for a CC BY picture, and for any picture entry that might be one."""
    kind = entry.get("kind")
    if kind == "ai_picture" or kind in KINDS_THAT_NEED_NO_LICENCE_LINE:
        return False
    licence = _text_or_none(entry, "licence")
    if licence is None:
        logger.warning("A credit entry has no readable licence; crediting it to be safe.")
        return True
    if licence.lower().startswith("cc by"):
        return True
    if _licence_needs_no_credit(licence):
        return False
    logger.warning("A credit entry has an unknown licence; crediting it to be safe.")
    return True


def _licence_needs_no_credit(licence: str) -> bool:
    """True for a licence named CC0, public domain, PD, PDM or Pexels."""
    lowercase_licence = licence.lower()
    if any(word in lowercase_licence for word in NO_CREDIT_NEEDED_LICENCE_WORDS):
        return True
    return PUBLIC_DOMAIN_SHORT_NAME.search(lowercase_licence) is not None


def _is_video(entry: Mapping[str, object]) -> bool:
    """An entry is a video only when it says so; no label means a photo."""
    return entry.get("media") == "video"


def _word_for_pictures_used(entries: Sequence[Mapping[str, object]]) -> str:
    """ "Photos", "Videos" or "Photos and videos", to match the entries."""
    has_videos = any(_is_video(entry) for entry in entries)
    has_photos = any(not _is_video(entry) for entry in entries)
    if has_videos and has_photos:
        return "Photos and videos"
    return "Videos" if has_videos else "Photos"


def _link_for_entry(entry: Mapping[str, object]) -> str | None:
    """The entry's licence link, else its Commons page, else nothing."""
    return _text_or_none(entry, "licence_url") or _text_or_none(entry, "source_page")


def _same_link_key(link: str) -> str:
    """http and https, upper and lower case, and a trailing slash don't make two links."""
    without_scheme = link.split("://", 1)[-1]
    return without_scheme.lower().rstrip("/")


def _each_link_once(entries: Sequence[Mapping[str, object]]) -> list[str]:
    links_by_key: dict[str, str] = {}
    for entry in entries:
        link = _link_for_entry(entry)
        if link is not None:
            links_by_key.setdefault(_same_link_key(link), link)
    return list(links_by_key.values())


def _is_from_pexels(entry: Mapping[str, object]) -> bool:
    return "pexels" in (_text_or_none(entry, "licence") or "").lower()


def _is_share_alike(entry: Mapping[str, object]) -> bool:
    licence = _text_or_none(entry, "licence") or ""
    return licence.lower().startswith(SHARE_ALIKE_LICENCE_START)


def _maker_name(entry: Mapping[str, object]) -> str:
    """The maker's name on one line, without < and > (YouTube refuses them) and not too long."""
    name = re.sub(r"[<>]", "", _text_or_none(entry, "creator") or "")
    name = " ".join(name.split())
    if len(name) > MOST_MAKER_CHARACTERS:
        name = name[: MOST_MAKER_CHARACTERS - 1].rstrip() + "…"
    return name or NO_NAMED_MAKER


def _share_alike_line(
    entries: Sequence[Mapping[str, object]], *, has_pexels_clips: bool
) -> str | None:
    """Who made the CC BY-SA pictures, and that the video may be shared the same way; None
    when the video has none."""
    makers = list(dict.fromkeys(_maker_name(entry) for entry in entries if _is_share_alike(entry)))
    if not makers:
        return None
    video = "this video (except its Pexels clips)" if has_pexels_clips else "this video"
    return (
        f"Includes CC BY-SA work by {', '.join(makers)}, so {video} may be shared under "
        f"{SHARE_THE_VIDEO_UNDER}"
    )


def _build_credits_line(
    entries: Sequence[Mapping[str, object]], *, has_pexels_clips: bool
) -> str | None:
    if not entries:
        return None
    line = f"{_word_for_pictures_used(entries)} edited, credited on screen."
    links = _each_link_once(entries)
    if links:
        line += f" Licences: {', '.join(links)}"
    share_alike = _share_alike_line(entries, has_pexels_clips=has_pexels_clips)
    return f"{line}\n{share_alike}" if share_alike else line
