"""A video's credits as plain lines for the brief's panel (3D videos spec, "API and board").

The row stores credits in one of two shapes, chosen by its ``style``:

- **Card and old 3D videos** (``agents.video.video_outcome.CreditEntry``): ``ai_picture``
  (subject, model),
  ``commons_photo`` (subject, media, title, creator, licence and links; ``media`` is not shown
  in the line, and older entries lack it), ``voice`` and ``music`` (text).
- **Photo** (the first videos): one entry per frame, ``ai`` (model) or ``photo`` (title, creator,
  licence and links).

Each becomes one ``CreditLineOut``. An entry that can't be read is left out rather than failing
the whole brief, and only http(s) links are passed on, since the board makes them clickable.
"""

from typing import Literal

from pydantic import BaseModel, ValidationError

from core.db.videos_repo import VideoStyle

__all__ = ["CreditLineOut", "credit_lines"]


class CreditLineOut(BaseModel):
    """One credit, e.g. "Ada Lovelace: “Portrait” by Alfred Chalon, CC BY 4.0", with its links."""

    text: str
    source_url: str | None  # the photo's page
    licence_url: str | None


class _AiPicture(BaseModel):
    kind: Literal["ai_picture"]
    subject: str
    model: str | None = None


class _CommonsPhoto(BaseModel):
    kind: Literal["commons_photo"]
    subject: str
    title: str | None = None
    creator: str | None = None
    licence: str | None = None
    licence_url: str | None = None
    source_page: str | None = None


class _TextCredit(BaseModel):
    kind: Literal["voice", "music"]
    text: str


class _PhotoFrameAi(BaseModel):
    kind: Literal["ai"]
    frame: int
    ai_model: str | None = None


class _PhotoFramePhoto(BaseModel):
    kind: Literal["photo"]
    frame: int
    title: str | None = None
    creator: str | None = None
    license: str | None = None
    license_url: str | None = None
    source_page: str | None = None


def credit_lines(style: VideoStyle, stored: list[object] | None) -> list[CreditLineOut]:
    """The row's credits as lines, in their stored order; unreadable entries are left out."""
    read = _photo_line if style == "photo" else _credit_entry_line
    lines = (read(entry) for entry in stored or [])
    return [line for line in lines if line is not None]


def _credit_entry_line(entry: object) -> CreditLineOut | None:
    try:
        if _kind_of(entry) == "ai_picture":
            picture = _AiPicture.model_validate(entry)
            return _line(f"{picture.subject}: AI picture{_in_brackets(picture.model)}")
        if _kind_of(entry) == "commons_photo":
            photo = _CommonsPhoto.model_validate(entry)
            described = _photo_words(photo.title, photo.creator, photo.licence)
            return _line(
                f"{photo.subject}: {described}" if described else photo.subject,
                source_url=photo.source_page,
                licence_url=photo.licence_url,
            )
        if _kind_of(entry) in ("voice", "music"):
            return _line(_TextCredit.model_validate(entry).text)
    except ValidationError:
        return None
    return None


def _photo_line(entry: object) -> CreditLineOut | None:
    try:
        if _kind_of(entry) == "ai":
            picture = _PhotoFrameAi.model_validate(entry)
            return _line(f"Frame {picture.frame}: AI picture{_in_brackets(picture.ai_model)}")
        if _kind_of(entry) == "photo":
            photo = _PhotoFramePhoto.model_validate(entry)
            described = _photo_words(photo.title, photo.creator, photo.license)
            return _line(
                f"Frame {photo.frame}: {described or 'photo'}",
                source_url=photo.source_page,
                licence_url=photo.license_url,
            )
    except ValidationError:
        return None
    return None


def _kind_of(entry: object) -> object:
    return entry.get("kind") if isinstance(entry, dict) else None


def _photo_words(title: str | None, creator: str | None, licence: str | None) -> str:
    """“<title>” by <creator>, <licence>, leaving out whatever is missing."""
    words = f"“{title}”" if title else ""
    if creator:
        words = f"{words} by {creator}" if words else f"By {creator}"
    if licence:
        words = f"{words}, {licence}" if words else licence
    return words


def _in_brackets(text: str | None) -> str:
    return f" ({text})" if text else ""


def _line(
    text: str, *, source_url: str | None = None, licence_url: str | None = None
) -> CreditLineOut:
    return CreditLineOut(
        text=text, source_url=_web_link(source_url), licence_url=_web_link(licence_url)
    )


def _web_link(url: str | None) -> str | None:
    return url if url is not None and url.startswith(("https://", "http://")) else None
