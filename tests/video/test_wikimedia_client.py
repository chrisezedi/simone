"""Wikidata and Commons client tests. No network: an httpx2 MockTransport answers with JSON
recorded from the real APIs on 2026-12-04 (tests/video/fixtures/), or small hand-made answers
for cases the recordings don't cover."""

import json
from dataclasses import dataclass, field
from pathlib import Path

import httpx2
import pytest

from agents.video.frame_subjects import SubjectKind
from agents.video.wikimedia_client import (
    ALLOWED_LICENCE_CATEGORIES,
    SEARCH_TOO_BUSY_TRIES,
    SEARCH_TOO_BUSY_WAIT_SECONDS,
    USER_AGENT,
    CommonsFile,
    WikimediaClient,
    WikimediaUnavailableError,
    commons_file_problem,
    description_fits_kind,
    description_says,
)

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name: str) -> object:
    loaded: object = json.loads((FIXTURES / name).read_text())
    return loaded


Reply = httpx2.Response | Exception


@dataclass
class Harness:
    """Answers requests in turn, and keeps a fake clock that moves only when the client sleeps,
    noting when each request was sent."""

    replies: list[Reply]
    requests: list[httpx2.Request] = field(default_factory=list)
    sleeps: list[float] = field(default_factory=list)
    now: float = 1000.0
    sent_at: list[float] = field(default_factory=list)

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        self.sent_at.append(self.now)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def clock(self) -> float:
        return self.now


def build(*replies: Reply) -> tuple[WikimediaClient, Harness]:
    harness = Harness(replies=list(replies))
    http = httpx2.Client(transport=httpx2.MockTransport(harness.handler))
    client = WikimediaClient(http_client=http, sleep=harness.sleep, clock=harness.clock)
    return client, harness


def commons_file(**changes: object) -> CommonsFile:
    """A file that passes every rule; each test changes one thing."""
    base = CommonsFile(
        title="File:Jensen Huang at Stanford.jpg",
        page_url="https://commons.wikimedia.org/wiki/File:Jensen_Huang_at_Stanford.jpg",
        picture_url="https://upload.wikimedia.org/x/1080px-Jensen_Huang_at_Stanford.jpg",
        width=1080,
        height=1440,
        mime="image/jpeg",
        artist="Anders Eidesvik",
        licence_name="CC BY 4.0",
        licence_url="https://creativecommons.org/licenses/by/4.0",
        restrictions="",
        categories=["Jen-Hsun Huang in 2026", "Stanford Graduate School of Business"],
        date_taken="2026-04-09 16:32:35",
        is_logo=False,
    )
    return base.model_copy(update=changes)


class TestFindingTheEntity:
    def test_jensen_huang_resolves_to_his_qid(self) -> None:
        client, harness = build(
            httpx2.Response(200, json=fixture("wikidata_search_jensen_huang.json"))
        )
        entity = client.find_entity("Jensen Huang", "person")
        assert entity is not None
        assert entity.qid == "Q305177"
        request = harness.requests[0]
        assert request.url.host == "www.wikidata.org"
        assert request.url.params["action"] == "wbsearchentities"
        assert request.url.params["search"] == "Jensen Huang"
        assert request.headers["user-agent"] == USER_AGENT

    def test_the_top_match_whose_description_fits_the_kind_wins(self) -> None:
        answer = {
            "search": [
                {"id": "Q1", "label": "Mercury", "description": "chemical element"},
                {"id": "Q2", "label": "Mercury", "description": "planet in the Solar System"},
                {"id": "Q3", "label": "Mercury", "description": "city in Nevada, United States"},
            ]
        }
        client, _ = build(httpx2.Response(200, json=answer))
        entity = client.find_entity("Mercury", "place")
        assert entity is not None and entity.qid == "Q3"

    def test_no_fitting_description_takes_an_exact_label_match_only(self) -> None:
        answer = {
            "search": [
                {"id": "Q9", "label": "Jensen Huang Professorship", "description": "chair"},
                {"id": "Q8", "label": "Blackwell", "description": "something unusual"},
            ]
        }
        client, _ = build(httpx2.Response(200, json=answer), httpx2.Response(200, json=answer))
        found = client.find_entity("Blackwell", "product")
        assert found is not None and found.qid == "Q8"
        assert client.find_entity("Jensen Huang", "person") is None

    def test_a_named_place_takes_the_match_described_as_what_it_is(self) -> None:
        answer = {
            "search": [
                {"id": "Q1", "label": "Stamford Bridge", "description": "village in Yorkshire"},
                {
                    "id": "Q2",
                    "label": "Stamford Bridge",
                    "description": "football stadium in London",
                },
            ]
        }
        client, _ = build(httpx2.Response(200, json=answer), httpx2.Response(200, json=answer))
        found = client.find_entity_described_as("Stamford Bridge", "football stadium")
        assert found is not None and found.qid == "Q2"
        assert client.find_entity_described_as("Stamford Bridge", "dam") is None

    def test_a_wrong_word_still_finds_the_only_entry_with_that_exact_name(self) -> None:
        answer = {
            "search": [
                {
                    "id": "Q7",
                    "label": "Port Lockroy",
                    "description": "natural harbour in Antarctica",
                },
                {"id": "Q8", "label": "Port Lockroy museum", "description": "museum"},
            ]
        }
        client, _ = build(httpx2.Response(200, json=answer))
        found = client.find_entity_described_as("Port Lockroy", "post office")
        assert found is not None and found.qid == "Q7"

    def test_a_name_with_what_it_is_in_it_is_searched_again_without_those_words(self) -> None:
        # Wikidata finds nothing for "Pantanal wetlands"; "Pantanal" is the wetland's label.
        nothing: dict[str, list[object]] = {"search": []}
        shorter = {
            "search": [
                {"id": "Q157603", "label": "Pantanal", "description": "tropical wetland in Brazil"},
                {"id": "Q61251303", "label": "Pantanal", "description": "town in Mexico"},
            ]
        }
        client, harness = build(
            httpx2.Response(200, json=nothing), httpx2.Response(200, json=shorter)
        )
        found = client.find_entity_described_as("Pantanal wetlands", "wetland")
        assert found is not None and found.qid == "Q157603"
        assert harness.requests[1].url.params["search"] == "Pantanal"

    def test_the_shorter_name_must_be_described_as_what_it_is(self) -> None:
        # Only the full name may count on its label alone: "Pantanal" alone is also a town.
        nothing: dict[str, list[object]] = {"search": []}
        shorter = {"search": [{"id": "Q1", "label": "Pantanal", "description": "town in Mexico"}]}
        client, _ = build(httpx2.Response(200, json=nothing), httpx2.Response(200, json=shorter))
        assert client.find_entity_described_as("Pantanal wetlands", "wetland") is None

    def test_disambiguation_pages_are_skipped(self) -> None:
        answer = {
            "search": [
                {"id": "Q1", "label": "Huang", "description": "Wikimedia disambiguation page"},
            ]
        }
        client, _ = build(httpx2.Response(200, json=answer))
        assert client.find_entity("Huang", "person") is None


class TestImageClaims:
    def test_p18_gives_the_file_name(self) -> None:
        client, harness = build(
            httpx2.Response(200, json=fixture("wikidata_claims_p18_jensen_huang.json"))
        )
        assert client.image_files("Q305177", "P18") == [
            "Jensen Huang Stanford 2026-04-30 010 (cropped).jpg"
        ]
        params = harness.requests[0].url.params
        assert (params["action"], params["entity"], params["property"]) == (
            "wbgetclaims",
            "Q305177",
            "P18",
        )

    def test_p154_gives_the_logo(self) -> None:
        client, _ = build(httpx2.Response(200, json=fixture("wikidata_claims_p154_nvidia.json")))
        assert client.image_files("Q182477", "P154") == ["NVIDIA logo.svg"]

    def test_no_claim_gives_no_files(self) -> None:
        client, _ = build(httpx2.Response(200, json={"claims": {}}))
        assert client.image_files("Q1", "P18") == []


class TestCommonsFiles:
    def test_file_details_read_the_licence_artist_and_scaled_url(self) -> None:
        client, harness = build(
            httpx2.Response(200, json=fixture("commons_imageinfo_jensen_huang_p18.json"))
        )
        [details] = client.file_details(["Jensen Huang Stanford 2026-04-30 010 (cropped).jpg"])
        assert details.title == "File:Jensen Huang Stanford 2026-04-30 010 (cropped).jpg"
        assert details.licence_name == "CC BY-SA 4.0"
        assert details.restrictions == "personality"
        assert details.artist == "Anderseidesvik"  # HTML stripped
        assert details.picture_url.startswith("https://thumb.wikimedia.org/")  # used as returned
        assert (details.width, details.height) == (1080, 1438)
        assert details.page_url.startswith("https://commons.wikimedia.org/wiki/File:")
        assert "Personality rights warning" in details.categories
        assert details.description.startswith("Jensen Huang, founder and CEO of Nvidia")
        params = harness.requests[0].url.params
        assert "ImageDescription" in params["iiextmetadatafilter"]
        assert params["titles"] == "File:Jensen Huang Stanford 2026-04-30 010 (cropped).jpg"
        assert params["iiurlwidth"] == "1080"
        assert harness.requests[0].headers["user-agent"] == USER_AGENT

    def test_his_p18_is_allowed_though_it_is_by_sa(self) -> None:
        client, _ = build(
            httpx2.Response(200, json=fixture("commons_imageinfo_jensen_huang_p18.json"))
        )
        [details] = client.file_details(["Jensen Huang Stanford 2026-04-30 010 (cropped).jpg"])
        assert commons_file_problem(details, "modern") is None

    def test_the_depicts_search_finds_files_showing_the_qid(self) -> None:
        client, harness = build(
            httpx2.Response(200, json=fixture("commons_depicts_search_jensen_huang.json"))
        )
        files = client.files_depicting("Q305177")
        params = harness.requests[0].url.params
        assert params["gsrsearch"] == "haswbstatement:P180=Q305177 filetype:bitmap"
        assert params["gsrnamespace"] == "6"
        assert len(files) == 50  # the recording asked for 50; the client asks for a few
        passing = [f for f in files if commons_file_problem(f, "modern") is None]
        # All but two are CC BY, CC BY-SA or public domain with at most a personality warning, and
        # big enough.
        assert len(passing) == 48
        assert {f.licence_name for f in passing} <= {"CC BY 4.0", "CC BY-SA 4.0", "Public domain"}

    def test_search_results_keep_the_search_order(self) -> None:
        answer = {
            "query": {
                "pages": [
                    _page("File:B.jpg", index=2),
                    _page("File:A.jpg", index=1),
                ]
            }
        }
        client, _ = build(httpx2.Response(200, json=answer))
        assert [f.title for f in client.files_depicting("Q1")] == ["File:A.jpg", "File:B.jpg"]

    def test_photos_of_something_generic_are_searched_among_allowed_licences(self) -> None:
        answer = {"query": {"pages": [_page("File:B.jpg", index=2), _page("File:A.jpg", index=1)]}}
        client, harness = build(httpx2.Response(200, json=answer))
        assert [f.title for f in client.photos_of("hydroelectric dam")] == [
            "File:A.jpg",
            "File:B.jpg",
        ]
        params = harness.requests[0].url.params
        assert params["gsrsearch"] == (
            f"hydroelectric dam incategory:{ALLOWED_LICENCE_CATEGORIES} filetype:bitmap"
        )
        assert params["gsrnamespace"] == "6"

    def test_a_logo_is_marked_as_one(self) -> None:
        answer = {"query": {"pages": [_page("File:NVIDIA logo.svg", mime="image/svg+xml")]}}
        client, _ = build(httpx2.Response(200, json=answer))
        [logo] = client.file_details(["NVIDIA logo.svg"], logos=True)
        assert logo.is_logo


class TestFailures:
    def test_server_errors_are_retried_then_reported(self) -> None:
        client, harness = build(
            httpx2.Response(503), httpx2.ReadTimeout("slow"), httpx2.Response(502)
        )
        with pytest.raises(WikimediaUnavailableError):
            client.find_entity("Nvidia", "organisation")
        assert harness.sleeps == [1.0, 4.0]

    def test_unreadable_json_is_reported(self) -> None:
        client, _ = build(*[httpx2.Response(200, content=b"not json")] * 3)
        with pytest.raises(WikimediaUnavailableError):
            client.image_files("Q1", "P18")

    def test_a_download_sends_the_user_agent_and_returns_none_on_failure(self) -> None:
        client, harness = build(
            httpx2.Response(200, content=b"jpeg", headers={"content-type": "image/jpeg"}),
            httpx2.Response(404),
        )
        downloaded = client.download("https://upload.wikimedia.org/x.jpg")
        assert downloaded is not None and downloaded.data == b"jpeg"
        assert harness.requests[0].headers["user-agent"] == USER_AGENT
        assert client.download("https://upload.wikimedia.org/y.jpg") is None
        assert len(harness.requests) == 2  # a 404 isn't tried again


class TestDownloadRetry:
    def test_a_429_download_waits_as_long_as_retry_after_says_then_retries(self) -> None:
        client, harness = build(
            httpx2.Response(429, headers={"retry-after": "6"}),
            httpx2.Response(200, content=b"jpeg", headers={"content-type": "image/jpeg"}),
        )
        downloaded = client.download_photo("https://upload.wikimedia.org/x.jpg")
        assert downloaded is not None and downloaded.data == b"jpeg"
        assert harness.sleeps == [6.0]

    def test_a_503_download_backs_off_then_retries(self) -> None:
        client, harness = build(
            httpx2.Response(503),
            httpx2.Response(200, content=b"jpeg", headers={"content-type": "image/jpeg"}),
        )
        downloaded = client.download("https://upload.wikimedia.org/x.jpg")
        assert downloaded is not None and downloaded.data == b"jpeg"
        assert harness.sleeps == [1.0]

    def test_a_download_still_rate_limited_after_3_tries_says_commons_is_unavailable(
        self,
    ) -> None:
        client, harness = build(*[httpx2.Response(429)] * 3)
        with pytest.raises(WikimediaUnavailableError):
            client.download_photo("https://upload.wikimedia.org/x.jpg")
        assert len(harness.requests) == 3

    def test_the_plain_download_still_returns_none_when_commons_stays_busy(self) -> None:
        client, harness = build(*[httpx2.Response(503)] * 3)
        assert client.download("https://upload.wikimedia.org/x.jpg") is None
        assert len(harness.requests) == 3

    def test_other_failing_statuses_are_not_retried(self) -> None:
        client, harness = build(httpx2.Response(500))
        assert client.download_photo("https://upload.wikimedia.org/x.jpg") is None
        assert len(harness.requests) == 1


class TestPacing:
    def test_requests_are_at_least_a_second_apart(self) -> None:
        claims = fixture("wikidata_claims_p18_jensen_huang.json")
        client, harness = build(
            httpx2.Response(200, json=claims),
            httpx2.Response(200, json=claims),
            httpx2.Response(200, content=b"jpeg", headers={"content-type": "image/jpeg"}),
        )
        client.image_files("Q305177", "P18")
        client.image_files("Q305177", "P18")
        client.download("https://upload.wikimedia.org/x.jpg")  # downloads are paced too
        first, second, third = harness.sent_at
        assert second - first >= 1.0
        assert third - second >= 1.0

    def test_a_429_waits_as_long_as_retry_after_says_then_retries(self) -> None:
        client, harness = build(
            httpx2.Response(429, headers={"retry-after": "7"}),
            httpx2.Response(200, json=fixture("wikidata_search_jensen_huang.json")),
        )
        entity = client.find_entity("Jensen Huang", "person")
        assert entity is not None
        assert harness.sent_at[1] - harness.sent_at[0] >= 7.0

    def test_a_429_that_keeps_coming_gives_up_after_a_few_tries(self) -> None:
        client, harness = build(*[httpx2.Response(429)] * 3)
        with pytest.raises(WikimediaUnavailableError):
            client.find_entity("Jensen Huang", "person")
        assert len(harness.requests) == 3

    def test_the_user_agent_says_who_to_contact_without_personal_details(self) -> None:
        # Wikimedia allows far fewer requests from a client that gives no contact.
        assert "https://www.youtube.com/@example_channel" in USER_AGENT
        assert "bot" in USER_AGENT.casefold()

    def test_maxlag_is_sent_and_a_lagged_answer_is_retried_after_its_wait(self) -> None:
        lagged = httpx2.Response(
            200,
            headers={"retry-after": "5"},
            json={"error": {"code": "maxlag", "info": "Waiting for a replica: 0.8 seconds"}},
        )
        client, harness = build(
            lagged, httpx2.Response(200, json=fixture("wikidata_claims_p18_jensen_huang.json"))
        )
        assert client.image_files("Q305177", "P18")
        assert harness.requests[0].url.params["maxlag"] == "5"
        assert harness.sent_at[1] - harness.sent_at[0] >= 5.0

    def test_a_too_busy_search_is_asked_again_within_seconds_until_it_answers(self) -> None:
        too_busy = httpx2.Response(
            200,
            json={
                "error": {
                    "code": "cirrussearch-too-busy-error",
                    "info": "Search is currently too busy. Please try again later.",
                }
            },
        )
        client, harness = build(
            *[too_busy] * (SEARCH_TOO_BUSY_TRIES - 1),
            httpx2.Response(200, json=fixture("wikidata_claims_p18_jensen_huang.json")),
        )
        assert client.image_files("Q305177", "P18")
        waited = harness.sent_at[1] - harness.sent_at[0]
        assert SEARCH_TOO_BUSY_WAIT_SECONDS <= waited < 10

    def test_a_search_that_stays_too_busy_is_given_up_on(self) -> None:
        too_busy = httpx2.Response(
            200, json={"error": {"code": "cirrussearch-too-busy-error", "info": "busy"}}
        )
        client, harness = build(*[too_busy] * SEARCH_TOO_BUSY_TRIES)
        with pytest.raises(WikimediaUnavailableError):
            client.image_files("Q1", "P18")
        assert len(harness.requests) == SEARCH_TOO_BUSY_TRIES

    def test_another_api_error_is_reported(self) -> None:
        refused = httpx2.Response(200, json={"error": {"code": "badvalue", "info": "no"}})
        client, _ = build(refused)
        with pytest.raises(WikimediaUnavailableError):
            client.image_files("Q1", "P18")


class TestLicenceRules:
    @pytest.mark.parametrize(
        "licence",
        ["CC BY 4.0", "CC BY 2.0", "CC BY 3.0 us", "CC0", "CC0 1.0", "Public domain", "PDM"],
    )
    def test_allowed_licences(self, licence: str) -> None:
        assert commons_file_problem(commons_file(licence_name=licence), "modern") is None

    @pytest.mark.parametrize(
        "licence",
        ["CC BY-SA 4.0", "CC BY-SA 3.0", "CC BY-SA 3.0 de", "CC BY-SA 2.5", "CC BY-SA 2.0"],
    )
    def test_share_alike_licences_are_allowed_from_version_2(self, licence: str) -> None:
        assert commons_file_problem(commons_file(licence_name=licence), "modern") is None

    def test_a_search_asks_for_share_alike_photos_too(self) -> None:
        for version in ("4.0", "3.0", "2.5", "2.0"):
            assert f"CC-BY-SA-{version}" in ALLOWED_LICENCE_CATEGORIES.split("|")

    @pytest.mark.parametrize(
        "licence",
        [
            "CC BY-SA 1.0",
            "CC BY-SA",
            "CC BY-NC 2.0",
            "CC BY-ND 4.0",
            "CC BY-NC-SA 3.0",
            "GFDL",
            "Fair use",
            "GODL-India",
            "",
        ],
    )
    def test_rejected_licences(self, licence: str) -> None:
        problem = commons_file_problem(commons_file(licence_name=licence), "modern")
        assert problem is not None and "licence" in problem

    def test_only_a_personality_warning_is_allowed(self) -> None:
        assert commons_file_problem(commons_file(restrictions="personality"), "modern") is None

    @pytest.mark.parametrize("restrictions", ["trademarked", "personality|trademarked", "ddr"])
    def test_any_other_restriction_is_rejected(self, restrictions: str) -> None:
        problem = commons_file_problem(commons_file(restrictions=restrictions), "modern")
        assert problem is not None and "restriction" in problem

    @pytest.mark.parametrize(
        "category",
        [
            "Satirical images of Donald Trump",
            "Caricatures of politicians",
            "Photomontages",
            "Retouched pictures",
            "Parodies",
            "Internet memes",
            "Political cartoons",
            "SATIRE",
        ],
    )
    def test_satire_and_edited_categories_are_rejected(self, category: str) -> None:
        problem = commons_file_problem(
            commons_file(categories=["People in 2026", category]), "modern"
        )
        assert problem is not None and category in problem

    def test_a_category_merely_containing_meme_letters_is_fine(self) -> None:
        file = commons_file(categories=["Memento Park"])
        assert commons_file_problem(file, "modern") is None

    def test_an_old_photo_is_rejected_on_a_modern_line(self) -> None:
        old = commons_file(date_taken="1968-05-04")
        problem = commons_file_problem(old, "modern")
        assert problem is not None and "1968" in problem
        assert commons_file_problem(old, "historical") is None

    @pytest.mark.parametrize("date_taken", [None, "", "unknown date", "2001", "circa 2005"])
    def test_unknown_or_recent_dates_pass(self, date_taken: str | None) -> None:
        assert commons_file_problem(commons_file(date_taken=date_taken), "modern") is None

    def test_only_bitmaps_unless_a_logo(self) -> None:
        svg = commons_file(mime="image/svg+xml")
        assert commons_file_problem(svg, "modern") is not None
        assert commons_file_problem(svg.model_copy(update={"is_logo": True}), "modern") is None
        assert commons_file_problem(commons_file(mime="video/webm"), "modern") is not None

    def test_a_small_picture_is_rejected(self) -> None:
        problem = commons_file_problem(commons_file(width=640, height=480), "modern")
        assert problem is not None and "small" in problem


def _page(title: str, *, index: int = 1, mime: str = "image/jpeg") -> dict[str, object]:
    return {
        "title": title,
        "index": index,
        "imageinfo": [
            {
                "thumburl": f"https://upload.wikimedia.org/{title}.png",
                "thumbwidth": 1080,
                "thumbheight": 1080,
                "descriptionurl": f"https://commons.wikimedia.org/wiki/{title}",
                "mime": mime,
                "extmetadata": {
                    "LicenseShortName": {"value": "Public domain"},
                    "Artist": {"value": "<b>Someone</b>"},
                },
            }
        ],
    }


@pytest.mark.parametrize(
    ("description", "kind", "fits"),
    [
        ("capital and largest city of Poland", "place", True),
        ("Polish banker and statesman", "organisation", False),  # not "bank" or "state"
        ("Polish banker and statesman", "place", False),
        ("Warsaw-born fashion model", "event", False),  # not "war"
        ("2008 global financial crisis", "event", True),
        ("American technology company", "organisation", True),
        ("series of graphics processing units", "product", True),
        ("American businessperson (born 1963)", "person", True),
        ("multi-sport events held every four years (Olympics)", "event", True),
    ],
)
def test_a_description_fits_a_kind_only_on_whole_words(
    description: str, kind: SubjectKind, fits: bool
) -> None:
    assert description_fits_kind(description, kind) is fits


@pytest.mark.parametrize(
    ("description", "what_it_is", "says"),
    [
        ("dam in Kainji, Niger State, Nigeria", "dam", True),
        ("capital of Syria, Damascus", "dam", False),
        ("football stadium in Fulham, London", "football stadium", True),
        ("multi-use stadiums in London", "football stadium", False),
        ("largest city and former capital of Nigeria", "city", True),
        ("anything at all", "", False),
    ],
)
def test_a_description_says_what_a_place_is_only_on_whole_words(
    description: str, what_it_is: str, says: bool
) -> None:
    assert description_says(description, what_it_is) is says


def test_any_of_several_words_may_say_what_a_place_is() -> None:
    answer = {
        "search": [
            {"id": "Q1", "label": "Port Lockroy", "description": "natural harbour in Antarctica"},
            {
                "id": "Q2",
                "label": "Port Lockroy",
                "description": "former research station, now a museum",
            },
        ]
    }
    client, _ = build(httpx2.Response(200, json=answer), httpx2.Response(200, json=answer))
    found = client.find_entity_described_as("Port Lockroy", "post office, museum")
    assert found is not None and found.qid == "Q2"
    assert client.find_entity_described_as("Port Lockroy", "post office") is None  # two entries
