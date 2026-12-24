"""Wikidata and Wikimedia Commons: real photos of the people, organisations and places a line
names (the "named things first" picture search).

Four calls, all free, keyless and read-only:
- Wikidata ``wbsearchentities``: a name to its Wikidata id (QID), taking the top match whose
  description fits the kind of thing (a person, a place...).
- Wikidata ``wbgetclaims``: the entity's image (P18), or an organisation's logo (P154).
- Commons search ``haswbstatement:P180=<QID>``: files marked as depicting the entity.
- Commons ``imageinfo`` with ``extmetadata``: each file's licence, artist, restrictions,
  categories and date taken, and a URL scaled to about 1080 px wide.

Every request sends a User-Agent with the owner's public YouTube channel as the contact
(Wikimedia asks automated clients for one) and no personal details. Requests are polite
(Wikimedia's API etiquette): one at a time, at least a second apart, through one limiter shared
by every call, downloads included; API calls send ``maxlag=5``, so a lagging server answers
"maxlag" instead of working harder. A 429 or a maxlag answer waits as long as its Retry-After
says (or backs off) and is tried again; a "search is too busy" answer (Commons overloaded by
everyone at once) comes at random, about half the time on a bad day, so the search is asked again
every few seconds, up to ``SEARCH_TOO_BUSY_TRIES`` times. The other failures follow the retry rules
of Simone's other clients: 3 tries.
A download answered 429 or 503 is retried the same way (``download_photo`` then says Commons is
unavailable; ``download`` returns ``None``); any other failed download isn't retried.

``commons_file_problem`` holds the rules a file must pass before it is used:
only CC0, public domain, CC BY and CC BY-SA 2.0 or later (owner decision, 2026-12-16: BY-SA is
fine, as the owner doesn't mind others reusing the videos; no NC, ND, GFDL or fair use); no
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
from dataclasses import dataclass
from typing import Literal

import httpx2
from pydantic import BaseModel, ValidationError

from agents.video.frame_subjects import Era, SubjectKind
from core.llm.client import (
    CallFailure,
    call_with_retry_rules,
    failure_for_status,
    retry_after_seconds,
)

logger = logging.getLogger(__name__)

WIKIDATA_API = "https://www.wikidata.org/w/api.php"
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
# Wikimedia asks automated clients to say how to reach their owner, and allows 200 requests a minute
# instead of 10 when they do. The link is the owner's public channel (their choice, 2026-12-16).
USER_AGENT = (
    f"SimoneVideoBot/0.1 (https://www.youtube.com/@example_channel) httpx2/{httpx2.__version__}"
)
MAX_DOWNLOAD_BYTES = 25_000_000  # a photo bigger than this is skipped
MAX_VIDEO_DOWNLOAD_BYTES = 80_000_000  # a card's video, in its 720p or 1080p version
# A card's video must be at least 720p: the card is 920 px wide, a 480p video looks soft.
SMALLEST_CARD_VIDEO_WIDTH_PX = 1280
LARGEST_CARD_VIDEO_WIDTH_PX = 1920
# Commons makes a still of a video at any second, but only at its standard thumbnail widths.
VIDEO_STILL_WIDTH_PX = 500


@dataclass(frozen=True)
class DownloadedFile:
    data: bytes
    content_type: str | None


TIMEOUT_SECONDS = 30.0
MIN_SECONDS_BETWEEN_REQUESTS = 1.0
MAXLAG_SECONDS = "5"  # Wikimedia's recommended value for automated clients
# Commons' search turns requests away at once, at random, when it has too much work from everyone.
# Asking again soon works far better than waiting long: on 2026-12-17, 14 searches asked every 3
# seconds all got an answer, the slowest on its 10th try.
SEARCH_TOO_BUSY_WAIT_SECONDS = 3.0
SEARCH_TOO_BUSY_TRIES = 15
ENTITY_SEARCH_RESULTS = 7
DEPICTS_SEARCH_RESULTS = 5  # a few: the first that passes the rules and downloads is used
GENERIC_PHOTO_RESULTS = 50  # a good photo can be far down the results; the titles are scanned
VIDEO_RESULTS = 20
# Commons' licence categories for CC BY, CC BY-SA, CC0 and public domain, "|" meaning any.
ALLOWED_LICENCE_CATEGORIES = (
    "CC-BY-4.0|CC-BY-3.0|CC-BY-2.5|CC-BY-2.0"
    "|CC-BY-SA-4.0|CC-BY-SA-3.0|CC-BY-SA-2.5|CC-BY-SA-2.0"
    "|CC-Zero|PD-self|PD-user|PD-author|PD-USGov"
)
SCALED_WIDTH_PX = 1080
MIN_SHORT_SIDE_PX = 600
EARLIEST_MODERN_YEAR = 2000
EXTMETADATA_FIELDS = (
    "LicenseShortName|LicenseUrl|Restrictions|Categories|DateTimeOriginal|Artist|ObjectName"
    "|ImageDescription"
)
# A download answered with one of these is waited for and tried again (Commons is busy).
DOWNLOAD_BUSY_STATUSES = frozenset({429, 503})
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
# From 2.0 on, BY-SA lets a work made from it be shared under a later version (the credits line
# uses 4.0); 1.0 doesn't, and a name with no version can't be told apart from it.
CC_BY_SA_LICENCE = re.compile(r"cc[ -]by-sa[ -][2-4]\.\d(?: [a-z]{2,3})?")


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


class _Derivative(_Lenient):
    src: str = ""
    type: str = ""
    width: int | None = None


class _VideoInfo(_ImageInfo):
    duration: float | None = None
    derivatives: list[_Derivative] = []


class _Page(_Lenient):
    title: str
    index: int = 0
    missing: bool = False
    imageinfo: list[_ImageInfo] = []
    videoinfo: list[_VideoInfo] = []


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
    """One Commons file, with what the rules and the credits need."""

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
    description: str = ""  # ImageDescription, HTML stripped; "" when the page has none


@dataclass(frozen=True)
class CommonsVideo:
    """A Commons video a card may play: its file page (licence, creator, description), its
    length, the version to download (720p to 1080p wide) and where its stills are made."""

    file: CommonsFile  # picture_url is a still from its start
    seconds: float
    download_url: str
    still_url_pattern: str  # "{second}" in it is replaced by the second of the still

    def still_at(self, second: float) -> str:
        """The still's address; Commons only takes whole seconds (a fraction gives its
        default still)."""
        return self.still_url_pattern.replace("{second}", str(max(int(second), 0)))


@dataclass(frozen=True)
class _SearchTooBusy:
    """Commons' search turned the request away; asking again soon usually works."""

    detail: str
    wait_seconds: float


class WikimediaUnavailableError(Exception):
    """Wikidata or Commons couldn't be reached, or kept failing, after the retries."""


# --- the rules ----------------------------------------------------------------------------------


def commons_file_problem(file: CommonsFile, era: Era) -> str | None:
    """Why the file can't be used, or ``None`` when it passes every rule."""
    allowed_types = LOGO_TYPES if file.is_logo else BITMAP_TYPES
    if file.mime not in allowed_types:
        return f"not a photo ({file.mime or 'unknown type'})"
    return _rights_problem(file, era)


def commons_video_problem(file: CommonsFile, era: Era) -> str | None:
    """Why a video can't be used (the photo rules, without the photo file types), or
    ``None``."""
    if not file.mime.startswith(("video/", "application/ogg")):
        return f"not a video ({file.mime or 'unknown type'})"
    return _rights_problem(file, era)


def _rights_problem(file: CommonsFile, era: Era) -> str | None:
    """The rules every Commons file must pass: an allowed licence, no restriction, not satire
    or edited, not old for a modern line, and not too small."""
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
    return any(licence.fullmatch(name) for licence in (CC_BY_LICENCE, CC_BY_SA_LICENCE))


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


def description_says(description: str, what_it_is: str) -> bool:
    """Whether every word of ``what_it_is`` (or its plural) is a whole word of the description:
    "football stadium" fits "football stadium in Fulham, London"; "dam" doesn't fit "Damascus"."""
    text = description.casefold()
    words = re.findall(r"\w+", what_it_is.casefold())
    return bool(words) and all(re.search(rf"\b{re.escape(word)}(s|es)?\b", text) for word in words)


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
        entities = self._entities_named(name)
        for entity in entities:
            if description_fits_kind(entity.description, kind):
                return entity
        for entity in entities:
            if entity.label.casefold() == name.strip().casefold():
                return entity
        return None

    def find_entity_described_as(self, name: str, what_it_is: str) -> WikidataEntity | None:
        """The top match whose description says what it is ("Stamford Bridge" described as a
        "football stadium", not the village); failing that, the one entry named exactly
        ``name``; otherwise ``None`` (a wrong entity would show the wrong place).

        A name that carries what it is ("Pantanal wetlands") may find nothing, as Wikidata's
        label is just "Pantanal": it is searched again without those words, and only an entry
        described as what it is counts then (the bare "Pantanal" is also a town)."""
        alternatives = [word.strip() for word in what_it_is.split(",") if word.strip()]
        entities = self._entities_named(name)
        # "museum, research station, harbour": any of the plan's words may fit, the first entry
        # (Wikidata's best match) that fits one wins.
        for entity in entities:
            if any(description_says(entity.description, word) for word in alternatives):
                return entity
        # The plan's word may not be Wikidata's ("post office" for a harbour): an exact name
        # still counts, but only when one entry has it ("Stamford Bridge" has two).
        exact = [e for e in entities if e.label.casefold() == name.strip().casefold()]
        if len(exact) == 1:
            return exact[0]
        shorter_name = _without_words_of(name, alternatives)
        if entities or not shorter_name or shorter_name == name.strip():
            return None
        for entity in self._entities_named(shorter_name):
            if any(description_says(entity.description, word) for word in alternatives):
                return entity
        return None

    def _entities_named(self, name: str) -> list[WikidataEntity]:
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
        return [e for e in found if not _is_not_an_entity(e.description)]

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

    def photos_of(self, search_words: str, limit: int = GENERIC_PHOTO_RESULTS) -> list[CommonsFile]:
        """Bitmap files on Commons that a search for something generic finds ("hydroelectric
        dam"), in search order, only among files under a licence the rules allow (the rules
        still check each)."""
        params = {
            "action": "query",
            "generator": "search",
            "gsrsearch": f"{search_words} incategory:{ALLOWED_LICENCE_CATEGORIES} filetype:bitmap",
            "gsrnamespace": "6",
            "gsrlimit": str(limit),
            **_imageinfo_params(),
        }
        pages = sorted(self._get(COMMONS_API, params, _QueryAnswer).query.pages, key=_index)
        return _commons_files(pages, is_logo=False)

    def videos_of(self, search_words: str, limit: int = VIDEO_RESULTS) -> list[CommonsVideo]:
        """Video files on Commons that a search finds, in search order, only among files under a
        licence the rules allow, and only those with a version 720p to 1080p wide (the rules
        still check each)."""
        params = {
            "action": "query",
            "generator": "search",
            "gsrsearch": f"{search_words} incategory:{ALLOWED_LICENCE_CATEGORIES} filetype:video",
            "gsrnamespace": "6",
            "gsrlimit": str(limit),
            "prop": "videoinfo",
            "viprop": "url|size|mime|extmetadata|derivatives",
            "viurlwidth": str(VIDEO_STILL_WIDTH_PX),
            "viextmetadatafilter": EXTMETADATA_FIELDS,
            "format": "json",
            "formatversion": "2",
        }
        pages = sorted(self._get(COMMONS_API, params, _QueryAnswer).query.pages, key=_index)
        found = [_commons_video(page) for page in pages]
        return [video for video in found if video is not None]

    def download_video(self, url: str) -> bytes | None:
        """Download a video version; ``None`` when it can't be fetched or is too big. Raises
        ``WikimediaUnavailableError`` when Commons stays busy."""
        outcome = call_with_retry_rules(
            lambda: self._download_once(url, most_bytes=MAX_VIDEO_DOWNLOAD_BYTES),
            sleep=self._sleep,
        )
        if isinstance(outcome, CallFailure):
            raise WikimediaUnavailableError(outcome.detail)
        return outcome.data if outcome is not None else None

    def download(self, url: str) -> DownloadedFile | None:
        """Download a picture; ``None`` when it can't be fetched (the caller falls back), Commons
        staying busy included."""
        try:
            return self.download_photo(url)
        except WikimediaUnavailableError:
            return None

    def download_photo(self, url: str) -> DownloadedFile | None:
        """Download a picture, waiting and trying again (3 tries in all) while Commons answers
        429 or 503. Raises ``WikimediaUnavailableError`` when it is still busy after that;
        returns ``None`` when the picture can't be fetched for any other reason."""
        outcome = call_with_retry_rules(lambda: self._download_once(url), sleep=self._sleep)
        if isinstance(outcome, CallFailure):
            logger.warning("couldn't download %s: %s", url, outcome.detail)
            raise WikimediaUnavailableError(outcome.detail)
        return outcome

    def _download_once(
        self, url: str, most_bytes: int = MAX_DOWNLOAD_BYTES
    ) -> DownloadedFile | CallFailure | None:
        try:
            response = self._paced_get(url, params=None, follow_redirects=True)
        except httpx2.TransportError as error:
            logger.warning("couldn't download %s: %s", url, type(error).__name__)
            return None
        if response.status_code in DOWNLOAD_BUSY_STATUSES:
            detail = f"download status {response.status_code}"
            wait = retry_after_seconds(response.headers)
            return CallFailure("http", detail, response.status_code, "transient", wait)
        if response.status_code != 200:
            logger.warning("couldn't download %s: status %s", url, response.status_code)
            return None
        if len(response.content) > most_bytes:
            logger.warning("didn't use %s: %d bytes is too big", url, len(response.content))
            return None
        return DownloadedFile(
            data=response.content, content_type=response.headers.get("content-type")
        )

    def _get[T: BaseModel](self, url: str, params: dict[str, str], schema: type[T]) -> T:
        """The answer. A too-busy search is asked again every few seconds. Raises
        ``WikimediaUnavailableError`` when the search stays too busy or the request fails."""
        detail = ""
        for tries_made in range(1, SEARCH_TOO_BUSY_TRIES + 1):
            outcome: T | CallFailure | _SearchTooBusy = call_with_retry_rules(
                lambda: self._get_once(url, params, schema), sleep=self._sleep
            )
            if not isinstance(outcome, CallFailure | _SearchTooBusy):
                return outcome
            detail = outcome.detail
            if isinstance(outcome, CallFailure):
                break
            if tries_made < SEARCH_TOO_BUSY_TRIES:
                self._sleep(outcome.wait_seconds)
        logger.error("Wikimedia %s failed: %s", params.get("action"), detail)
        raise WikimediaUnavailableError(detail)

    def _get_once[T: BaseModel](
        self, url: str, params: dict[str, str], schema: type[T]
    ) -> T | CallFailure | _SearchTooBusy:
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


def _api_error_failure(
    api_error: _ApiErrorBody, wait: float | None
) -> CallFailure | _SearchTooBusy:
    """A lagging server ("maxlag") or a too-busy search is waited for and tried again; any
    other error isn't."""
    detail = f"API error {api_error.code}: {api_error.info}"[:200]
    if api_error.code == "maxlag":
        return CallFailure("http", detail, 200, "transient", wait)
    if _is_search_too_busy(api_error.code):
        return _SearchTooBusy(detail, wait or SEARCH_TOO_BUSY_WAIT_SECONDS)
    return CallFailure("bad_request", detail, 200, "never")


def _is_search_too_busy(error_code: str) -> bool:
    """Commons' search is overloaded: "cirrussearch-too-busy-error" and its relatives."""
    return error_code.startswith("cirrussearch-") and "too-busy" in error_code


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


def _without_words_of(name: str, what_it_is: Sequence[str]) -> str:
    """The name without the words that say what it is (or their plurals): "Pantanal wetlands"
    described as a "wetland" -> "Pantanal"."""
    said = {word for phrase in what_it_is for word in re.findall(r"\w+", phrase.casefold())}
    kept = [
        word
        for word in name.split()
        if not any(re.fullmatch(rf"{re.escape(s)}(s|es)?", word.casefold()) for s in said)
    ]
    return " ".join(kept)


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
                description=_metadata_text(info, "ImageDescription"),
            )
        )
    return files


def _commons_video(page: _Page) -> CommonsVideo | None:
    """A searched video page as a ``CommonsVideo``; ``None`` when it has no version 720p to
    1080p wide, no length or no still."""
    if page.missing or not page.videoinfo:
        return None
    info = page.videoinfo[0]
    if not info.duration or not info.thumburl or not info.width or not info.height:
        return None
    download_url = _card_video_version(info)
    if download_url is None:
        return None
    still = info.thumburl.split("?", 1)[0]
    prefix = f"/{VIDEO_STILL_WIDTH_PX}px-"
    if prefix not in still:
        return None
    file = _commons_files([page.model_copy(update={"imageinfo": [info]})], is_logo=False)
    if not file:
        return None
    return CommonsVideo(
        file=file[0].model_copy(update={"width": info.width, "height": info.height}),
        seconds=info.duration,
        download_url=download_url,
        still_url_pattern=still.replace(prefix, f"/{VIDEO_STILL_WIDTH_PX}px-seek%3D{{second}}-"),
    )


def _card_video_version(info: _VideoInfo) -> str | None:
    """The original when it is 720p to 1080p wide, else Commons' own version that is; the
    smallest such one, to keep the download small."""
    choices: list[tuple[int, str]] = [
        (derivative.width, derivative.src)
        for derivative in info.derivatives
        if derivative.width and derivative.src and derivative.type.startswith("video/webm")
    ]
    if info.width and info.url:
        choices.append((info.width, info.url))
    fitting = [
        (width, url)
        for width, url in choices
        if SMALLEST_CARD_VIDEO_WIDTH_PX <= width <= LARGEST_CARD_VIDEO_WIDTH_PX
    ]
    return min(fitting)[1] if fitting else None


def _metadata_text(info: _ImageInfo, field_name: str) -> str:
    """A metadata field as plain text ("" when missing): Commons gives some as HTML."""
    entry = info.extmetadata.get(field_name)
    if entry is None or entry.value is None:
        return ""
    return _plain_text(str(entry.value))
