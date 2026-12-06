"""Wikidata and Wikimedia Commons: real photos of the people, organisations and places a line
names (the "named things first" picture search).

Four calls, all free, keyless and read-only:
- Wikidata ``wbsearchentities``: a name to its Wikidata id (QID), taking the top match whose
  description fits the kind of thing (a person, a place...).
- Wikidata ``wbgetclaims``: the entity's image (P18), or an organisation's logo (P154).
- Commons search ``haswbstatement:P180=<QID>``: files marked as depicting the entity.
- Commons ``imageinfo`` with ``extmetadata``: each file's licence, artist, restrictions,
  categories and date taken, and a URL scaled to about 1080 px wide.

Every request sends a generic User-Agent (Wikimedia asks automated clients for one) with no
personal details. Requests are polite (Wikimedia's API etiquette): one at a time, at least a
second apart, through one limiter shared by every call, downloads included; API calls send
``maxlag=5``, so a lagging server answers "maxlag" instead of working harder. A 429 or a maxlag
answer waits as long as its Retry-After says (or backs off) and is tried again, under the retry
rules of Simone's other clients; after 3 tries the frame gives up on Wikimedia.

``commons_file_problem`` holds the rules a file must pass before the picking model sees it:
only CC0, public domain and CC BY (owner decision: no BY-SA, NC, ND, GFDL or fair use); no
restriction except the "personality" warning (owner, 2026-12-04: it is on almost every photo of
a living person); no satire, caricature, montage or retouched categories; and no photo taken
before 2000 on a line about now.
"""

import html
import logging
import re
import threading
import time
from collections.abc import Callable, Sequence
from typing import Literal

import httpx2
from pydantic import BaseModel, ValidationError

from simone.llm.client import (
    CallFailure,
    call_with_retry_rules,
    failure_for_status,
    retry_after_seconds,
)
from simone.video.frame_subjects import Era, SubjectKind
from simone.video.openverse_client import MAX_DOWNLOAD_BYTES, DownloadedFile

logger = logging.getLogger(__name__)

WIKIDATA_API = "https://www.wikidata.org/w/api.php"
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
USER_AGENT = "Simone-video/0.1 (personal research project)"
TIMEOUT_SECONDS = 30.0
MIN_SECONDS_BETWEEN_REQUESTS = 1.0
MAXLAG_SECONDS = "5"  # Wikimedia's recommended value for automated clients
ENTITY_SEARCH_RESULTS = 7
DEPICTS_SEARCH_RESULTS = 5  # a few: the picking model sees at most 8 candidates in all
SCALED_WIDTH_PX = 1080
MIN_SHORT_SIDE_PX = 600
EARLIEST_MODERN_YEAR = 2000
EXTMETADATA_FIELDS = (
    "LicenseShortName|LicenseUrl|Restrictions|Categories|DateTimeOriginal|Artist|ObjectName"
)
BITMAP_TYPES = frozenset({"image/jpeg", "image/png", "image/webp"})
LOGO_TYPES = BITMAP_TYPES | {"image/svg+xml"}  # Commons scales an SVG logo to a PNG

ImageProperty = Literal["P18", "P154"]  # P18: the entity's image; P154: its logo

# Words in a Wikidata description that show what kind of thing an entity is. Kept short and
# plain: it only has to tell "Mercury, city in Nevada" from "Mercury, chemical element".
DESCRIPTION_WORDS_BY_KIND: dict[SubjectKind, tuple[str, ...]] = {
    "person": (
        "born",
        "politician",
        "businessperson",
        "entrepreneur",
        "executive",
        "actor",
        "actress",
        "singer",
        "musician",
        "scientist",
        "writer",
        "journalist",
        "player",
        "president",
        "minister",
        "engineer",
        "economist",
        "investor",
        "athlete",
        "artist",
    ),
    "organisation": (
        "company",
        "corporation",
        "organization",
        "organisation",
        "agency",
        "university",
        "manufacturer",
        "institute",
        "party",
        "government",
        "ministry",
        "department",
        "foundation",
        "association",
        "bank",
        "business",
        "enterprise",
        "conglomerate",
        "club",
        "team",
        "union",
        "committee",
        "court",
        "council",
        "parliament",
        "congress",
        "senate",
    ),
    "place": (
        "city",
        "country",
        "town",
        "capital",
        "state",
        "province",
        "region",
        "river",
        "mountain",
        "island",
        "village",
        "county",
        "municipality",
        "district",
        "building",
        "airport",
        "sea",
        "lake",
        "ocean",
        "continent",
        "territory",
        "park",
        "street",
        "square",
        "port",
    ),
    "event": (
        "war",
        "election",
        "battle",
        "summit",
        "conference",
        "disaster",
        "pandemic",
        "epidemic",
        "earthquake",
        "olympic",
        "crisis",
        "festival",
        "attack",
        "event",
        "protest",
        "championship",
        "cup",
        "revolution",
        "hurricane",
        "storm",
        "launch",
        "mission",
    ),
    "product": (
        "software",
        "model",
        "product",
        "chip",
        "processor",
        "microarchitecture",
        "gpu",
        "graphics",
        "vehicle",
        "car",
        "phone",
        "smartphone",
        "series",
        "video game",
        "aircraft",
        "drug",
        "medication",
        "vaccine",
        "brand",
        "device",
        "computer",
        "console",
        "language model",
        "chatbot",
        "app",
        "spacecraft",
        "rocket",
        "satellite",
    ),
    "other": (),
}
NOT_AN_ENTITY_DESCRIPTIONS = ("disambiguation page", "family name", "given name", "surname")

ALLOWED_RESTRICTION = "personality"
EDITED_OR_SATIRE_CATEGORY = re.compile(
    r"\b(satir\w*|caricatur\w*|photomontages?|retouch\w*|parod\w*|memes?|cartoons?)\b",
    re.IGNORECASE,
)
CC_BY_LICENCE = re.compile(r"cc[ -]by(?:[ -]\d(?:\.\d)?)?(?: [a-z]{2,3})?")


class _Lenient(BaseModel):
    model_config = {"extra": "ignore"}


class WikidataEntity(_Lenient):
    id: str
    label: str = ""
    description: str = ""

    @property
    def qid(self) -> str:
        return self.id


class _EntitySearch(_Lenient):
    search: list[WikidataEntity] = []


class _ClaimValue(_Lenient):
    value: object = None


class _MainSnak(_Lenient):
    datavalue: _ClaimValue | None = None


class _Claim(_Lenient):
    mainsnak: _MainSnak
    rank: str = "normal"


class _Claims(_Lenient):
    claims: dict[str, list[_Claim]] = {}


class _MetadataValue(_Lenient):
    value: object = None


class _ImageInfo(_Lenient):
    thumburl: str | None = None
    thumbwidth: int | None = None
    thumbheight: int | None = None
    url: str | None = None
    width: int | None = None
    height: int | None = None
    descriptionurl: str = ""
    mime: str = ""
    extmetadata: dict[str, _MetadataValue] = {}


class _Page(_Lenient):
    title: str
    index: int = 0
    missing: bool = False
    imageinfo: list[_ImageInfo] = []


class _Query(_Lenient):
    pages: list[_Page] = []


class _QueryAnswer(_Lenient):
    query: _Query = _Query()


class _ApiErrorBody(_Lenient):
    code: str = ""
    info: str = ""


class _ApiErrorAnswer(_Lenient):
    """MediaWiki reports errors (including "maxlag") inside a 200 answer."""

    error: _ApiErrorBody | None = None


class CommonsFile(BaseModel):
    """One Commons file, with what the rules, the picking model and the credits need."""

    title: str  # "File:..."
    page_url: str  # the file's page on Commons, for the credits
    picture_url: str  # scaled to about 1080 px wide, used as Commons returned it
    width: int
    height: int
    mime: str
    artist: str | None  # HTML stripped
    licence_name: str  # LicenseShortName, e.g. "CC BY 4.0"
    licence_url: str | None
    restrictions: str  # "" when none; "|" between several
    categories: list[str]
    date_taken: str | None  # DateTimeOriginal, as written on the file page
    is_logo: bool  # a P154 logo, allowed only for organisations as a last resort


class WikimediaUnavailableError(Exception):
    """Wikidata or Commons couldn't be reached, or kept failing, after the retries."""


# --- the rules ----------------------------------------------------------------------------------


def commons_file_problem(file: CommonsFile, era: Era) -> str | None:
    """Why the file can't be used, or ``None`` when it passes every rule."""
    allowed_types = LOGO_TYPES if file.is_logo else BITMAP_TYPES
    if file.mime not in allowed_types:
        return f"not a photo ({file.mime or 'unknown type'})"
    if not _is_allowed_licence(file.licence_name):
        return f"licence not allowed: {file.licence_name or 'none given'}"
    restrictions = [r.strip() for r in file.restrictions.split("|") if r.strip()]
    other_restrictions = [r for r in restrictions if r.casefold() != ALLOWED_RESTRICTION]
    if other_restrictions:
        return f"has a restriction: {', '.join(other_restrictions)}"
    for category in file.categories:
        if EDITED_OR_SATIRE_CATEGORY.search(category):
            return f"satire or edited picture (category: {category})"
    year_taken = _year_taken(file.date_taken)
    if era == "modern" and year_taken is not None and year_taken < EARLIEST_MODERN_YEAR:
        return f"an old photo ({year_taken}) for a modern line"
    if min(file.width, file.height) < MIN_SHORT_SIDE_PX:
        return f"too small ({file.width}x{file.height})"
    return None


def _is_allowed_licence(licence_name: str) -> bool:
    name = " ".join(licence_name.casefold().split())
    if not name:
        return False
    if name.startswith("cc0") or name in {"pdm", "pd"} or name.startswith("public domain"):
        return True
    return CC_BY_LICENCE.fullmatch(name) is not None  # "cc by-sa" and the like don't match


def _year_taken(date_taken: str | None) -> int | None:
    if not date_taken:
        return None
    found = re.search(r"\b(1[0-9]{3}|20[0-9]{2})\b", _plain_text(date_taken))
    return int(found.group(1)) if found else None


def _plain_text(maybe_html: str) -> str:
    without_tags = re.sub(r"<[^>]+>", " ", maybe_html)
    return " ".join(html.unescape(without_tags).split())


def description_fits_kind(description: str, kind: SubjectKind) -> bool:
    """Whether a kind's word (or its plural) is a whole word of the description: "bank" must
    not match "banker", nor "war" match "Warsaw"."""
    text = description.casefold()
    return any(
        re.search(rf"\b{re.escape(word)}(s|es)?\b", text)
        for word in DESCRIPTION_WORDS_BY_KIND[kind]
    )


# --- the client ---------------------------------------------------------------------------------


class WikimediaClient:
    """Looks things up on Wikidata and Commons, and downloads pictures. Pass an
    ``httpx2.Client`` in tests. Raises ``WikimediaUnavailableError`` when a lookup keeps
    failing; ``download`` returns ``None`` instead."""

    def __init__(
        self,
        http_client: httpx2.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._http = http_client or httpx2.Client(timeout=TIMEOUT_SECONDS)
        self._sleep = sleep
        self._clock = clock
        self._one_request_at_a_time = threading.Lock()  # thumbnails download on 4 threads
        self._last_request_at: float | None = None

    def find_entity(self, name: str, kind: SubjectKind) -> WikidataEntity | None:
        """The top match whose description fits ``kind``; failing that, a match whose label is
        exactly ``name``; otherwise ``None`` (a wrong entity would show the wrong picture)."""
        params = {
            "action": "wbsearchentities",
            "search": name,
            "language": "en",
            "uselang": "en",
            "type": "item",
            "limit": str(ENTITY_SEARCH_RESULTS),
            "format": "json",
        }
        found = self._get(WIKIDATA_API, params, _EntitySearch).search
        entities = [e for e in found if not _is_not_an_entity(e.description)]
        for entity in entities:
            if description_fits_kind(entity.description, kind):
                return entity
        for entity in entities:
            if entity.label.casefold() == name.strip().casefold():
                return entity
        return None

    def image_files(self, qid: str, image_property: ImageProperty) -> list[str]:
        """The file names in the entity's P18 (image) or P154 (logo), preferred ones first."""
        params = {
            "action": "wbgetclaims",
            "entity": qid,
            "property": image_property,
            "format": "json",
        }
        claims = self._get(WIKIDATA_API, params, _Claims).claims.get(image_property, [])
        usable = [claim for claim in claims if claim.rank != "deprecated"]
        usable.sort(key=lambda claim: claim.rank != "preferred")
        return [
            claim.mainsnak.datavalue.value
            for claim in usable
            if claim.mainsnak.datavalue is not None
            and isinstance(claim.mainsnak.datavalue.value, str)
        ]

    def file_details(self, file_names: Sequence[str], *, logos: bool = False) -> list[CommonsFile]:
        """Each named file's details, in the order given (missing files left out)."""
        if not file_names:
            return []
        titles = [name if name.startswith("File:") else f"File:{name}" for name in file_names]
        params = {"action": "query", "titles": "|".join(titles), **_imageinfo_params()}
        pages = self._get(COMMONS_API, params, _QueryAnswer).query.pages
        by_title = {page.title: page for page in pages}
        ordered = [by_title[title] for title in titles if title in by_title]
        return _commons_files(ordered, is_logo=logos)

    def files_depicting(self, qid: str, limit: int = DEPICTS_SEARCH_RESULTS) -> list[CommonsFile]:
        """Bitmap files on Commons marked as depicting ``qid`` (P180), in search order."""
        params = {
            "action": "query",
            "generator": "search",
            "gsrsearch": f"haswbstatement:P180={qid} filetype:bitmap",
            "gsrnamespace": "6",
            "gsrlimit": str(limit),
            **_imageinfo_params(),
        }
        pages = sorted(self._get(COMMONS_API, params, _QueryAnswer).query.pages, key=_index)
        return _commons_files(pages, is_logo=False)

    def download(self, url: str) -> DownloadedFile | None:
        """Download a picture; ``None`` when it can't be fetched (the caller falls back)."""
        try:
            response = self._paced_get(url, params=None, follow_redirects=True)
        except httpx2.TransportError as error:
            logger.warning("couldn't download %s: %s", url, type(error).__name__)
            return None
        if response.status_code != 200:
            logger.warning("couldn't download %s: status %s", url, response.status_code)
            return None
        if len(response.content) > MAX_DOWNLOAD_BYTES:
            logger.warning("didn't use %s: %d bytes is too big", url, len(response.content))
            return None
        return DownloadedFile(
            data=response.content, content_type=response.headers.get("content-type")
        )

    def _get[T: BaseModel](self, url: str, params: dict[str, str], schema: type[T]) -> T:
        outcome = call_with_retry_rules(
            lambda: self._get_once(url, params, schema), sleep=self._sleep
        )
        if isinstance(outcome, CallFailure):
            logger.error("Wikimedia %s failed: %s", params.get("action"), outcome.detail)
            raise WikimediaUnavailableError(outcome.detail)
        return outcome

    def _get_once[T: BaseModel](
        self, url: str, params: dict[str, str], schema: type[T]
    ) -> T | CallFailure:
        try:
            response = self._paced_get(url, params={**params, "maxlag": MAXLAG_SECONDS})
        except httpx2.TransportError as error:
            return CallFailure(
                "http", f"transport error: {type(error).__name__}", None, "transient"
            )
        wait = retry_after_seconds(response.headers)
        if response.status_code != 200:
            detail = f"status {response.status_code}"
            return failure_for_status(response.status_code, detail, delay=wait)
        try:
            api_error = _ApiErrorAnswer.model_validate_json(response.content).error
            if api_error is not None:
                return _api_error_failure(api_error, wait)
            return schema.model_validate_json(response.content)
        except ValidationError:
            return CallFailure("provider_error", "unreadable answer", 200, "transient")

    def _paced_get(
        self, url: str, *, params: dict[str, str] | None, follow_redirects: bool = False
    ) -> httpx2.Response:
        """Send one request, at least a second after the one before, never two at once."""
        with self._one_request_at_a_time:
            if self._last_request_at is not None:
                waited = self._clock() - self._last_request_at
                if waited < MIN_SECONDS_BETWEEN_REQUESTS:
                    self._sleep(MIN_SECONDS_BETWEEN_REQUESTS - waited)
            try:
                return self._http.get(
                    url,
                    params=params,
                    headers={"User-Agent": USER_AGENT},
                    follow_redirects=follow_redirects,
                )
            finally:
                self._last_request_at = self._clock()


def _api_error_failure(api_error: _ApiErrorBody, wait: float | None) -> CallFailure:
    """A lagging server ("maxlag") is waited for and tried again; any other error isn't."""
    detail = f"API error {api_error.code}: {api_error.info}"[:200]
    if api_error.code == "maxlag":
        return CallFailure("http", detail, 200, "transient", wait)
    return CallFailure("bad_request", detail, 200, "never")


def _imageinfo_params() -> dict[str, str]:
    return {
        "prop": "imageinfo",
        "iiprop": "url|size|mime|extmetadata",
        "iiurlwidth": str(SCALED_WIDTH_PX),
        "iiextmetadatafilter": EXTMETADATA_FIELDS,
        "format": "json",
        "formatversion": "2",
    }


def _index(page: _Page) -> int:
    return page.index


def _is_not_an_entity(description: str) -> bool:
    text = description.casefold()
    return any(words in text for words in NOT_AN_ENTITY_DESCRIPTIONS)


def _commons_files(pages: Sequence[_Page], *, is_logo: bool) -> list[CommonsFile]:
    files: list[CommonsFile] = []
    for page in pages:
        if page.missing or not page.imageinfo:
            continue
        info = page.imageinfo[0]
        picture_url = info.thumburl or info.url
        width = info.thumbwidth or info.width
        height = info.thumbheight or info.height
        if picture_url is None or width is None or height is None:
            continue
        files.append(
            CommonsFile(
                title=page.title,
                page_url=info.descriptionurl,
                picture_url=picture_url,
                width=width,
                height=height,
                mime=info.mime,
                artist=_metadata_text(info, "Artist") or None,
                licence_name=_metadata_text(info, "LicenseShortName"),
                licence_url=_metadata_text(info, "LicenseUrl") or None,
                restrictions=_metadata_text(info, "Restrictions"),
                categories=[c for c in _metadata_text(info, "Categories").split("|") if c],
                date_taken=_metadata_text(info, "DateTimeOriginal") or None,
                is_logo=is_logo,
            )
        )
    return files


def _metadata_text(info: _ImageInfo, field_name: str) -> str:
    """A metadata field as plain text ("" when missing): Commons gives some as HTML."""
    entry = info.extmetadata.get(field_name)
    if entry is None or entry.value is None:
        return ""
    return _plain_text(str(entry.value))
