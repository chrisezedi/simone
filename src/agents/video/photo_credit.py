"""A real photo's credit (title, author, source, licence), as found on Wikimedia Commons, and
how its licence is named in the credits.

Photo videos also took photos from Openverse; their saved credits still read, which is why the
Openverse fields stay.
"""

from typing import Literal

from pydantic import BaseModel

__all__ = ["PhotoCredit", "PhotoSource", "licence_name"]

# wikimedia: found through what the line names (Wikidata and Commons); openverse: a search.
PhotoSource = Literal["openverse", "wikimedia", "pexels"]


class PhotoCredit(BaseModel):
    """A real photo's credit (TASL), from its Openverse record or its Commons file page.

    Credits saved before Commons was a source have no ``source``: they read as Openverse."""

    title: str | None
    creator: str | None
    creator_url: str | None
    license: str  # Openverse's code (by, cc0 or pdm), or Commons' name (e.g. "CC BY 4.0")
    license_version: str | None  # Openverse only: Commons' name includes the version
    license_url: str | None
    source_page: str | None  # Openverse's foreign_landing_url, or the Commons file page
    source: PhotoSource = "openverse"
    openverse_id: str | None = None
    commons_file: str | None = None  # "File:..." on Commons
    wikidata_qid: str | None = None  # the named thing the photo was found for

    @property
    def photo_key(self) -> str:
        """Tells one photo from another, so no photo is used for two frames."""
        return self.commons_file or self.openverse_id or self.source_page or ""


# Openverse's licence codes, for credits saved by photo videos.
LICENCE_NAMES = {"by": "CC BY", "cc0": "CC0", "pdm": "Public Domain Mark"}


def licence_name(credit: PhotoCredit) -> str:
    """E.g. "CC BY 4.0" (Commons names its licence in full), "CC BY 2.0", "CC0 1.0"."""
    if credit.source in ("wikimedia", "pexels"):
        return credit.license
    name = LICENCE_NAMES.get(credit.license, credit.license.upper())
    return f"{name} {credit.license_version}" if credit.license_version else name
