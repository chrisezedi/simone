"""The review-post routes (Publish, read, edit, write again) on the real test database. Simone's
Google client is wired in-process to the pretend Google, and the post draft writer is a fake, so
no real Google or model is ever reached."""

import json
import logging
import re
import subprocess
import threading
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlmodel import Session

from core.api.app import create_app
from core.api.board_only_requests import FOREIGN_ORIGIN_REFUSED
from core.api.connected_accounts_routes import (
    BOARD_ADDRESS_NEEDED,
    BOARD_ADDRESS_NOT_ALLOWED,
    ConnectedAccountsDependencies,
)
from core.api.post_routes import (
    ALREADY_WRITING_A_DRAFT,
    ANGLE_BRACKETS_REFUSED,
    CANNOT_EDIT_WHILE_WRITING,
    DESCRIPTION_TOO_LONG,
    DESCRIPTION_WITH_CREDITS_TOO_LONG,
    EDITS_NEED_CONSENT,
    GOOGLE_UNREACHABLE,
    INVALID_EDIT_REQUEST,
    INVALID_WRITE_AGAIN_REQUEST,
    NO_FINISHED_VIDEO,
    NO_POST_YET,
    NOT_FOUND,
    POST_IS_NOT_A_DRAFT,
    SERVER_IS_STOPPING,
    TITLE_IS_EMPTY,
    TITLE_TOO_LONG,
)
from core.api.secret_free_logs import install_secret_free_logs
from core.db.connected_accounts_repo import save_connected_account
from core.db.connection import SessionFactory, session_factory
from core.db.posts_repo import (
    DRAFT_INTERRUPTED_REASON,
    PostRecord,
    fail_draft,
    finish_draft,
    get_post_for_brief,
    interrupt_writing_draft_for_brief,
    make_post_for_finished_video,
    start_another_draft,
)
from tests.api.test_briefs_api import noop_runner, noop_script_writer, wait_until
from tests.api.test_connected_accounts_api import (
    BOARD,
    CLIENT_SECRET,
    ONE_DAY_LOGIN,
    PRETEND_ADDRESS,
    BrokenTransport,
    GoogleChoices,
    GoogleRefusesTransport,
    Harness,
    HarnessBuilder,
    RefusingTransport,
    account_now,
    come_back,
    google_decides,
    log_in,
)
from tests.db.test_posts_repo import make_finished_video
from tests.pretend_youtube.pretend_server import WRONG_SECRET_THE_TESTS_SEND

CC_BY_LICENCE = "https://creativecommons.org/licenses/by/4.0/"
CC_BY_CREDITS: list[object] = [
    {
        "kind": "commons_photo",
        "media": "photo",
        "subject": "A lion",
        "title": "Lion",
        "creator": "Ada",
        "licence": "CC BY 4.0",
        "licence_url": CC_BY_LICENCE,
        "source_page": "https://commons.wikimedia.org/wiki/File:Lion.jpg",
    },
    {"kind": "ai_picture", "subject": "A cub", "model": "Seedream 5.5"},
    {"kind": "voice", "text": "AI narration (Qwen)"},
]
CC_BY_CREDITS_LINE = f"Photos edited, credited on screen. Licences: {CC_BY_LICENCE}"
NO_CC_BY_CREDITS: list[object] = [
    {"kind": "commons_photo", "media": "photo", "licence": "CC0", "subject": "Moon"},
    {"kind": "voice", "text": "AI narration (Qwen)"},
]
POST_FIELDS = {
    "status",
    "draft_status",
    "draft_failure_reason",
    "title",
    "description",
    "credits_line",
    "privacy",
    "has_ai_content",
    "edited_by_owner",
    "numbers_to_check",
    "channel_name",
    "cannot_post_reason",
    "posting_failure_reason",
    "youtube_address",
}
THE_THREE_POSTS_BUTTONS = (
    ("/briefs/{id}/post/open", {"board_address": BOARD}),
    ("/briefs/{id}/post/edit", {"title": "Mine"}),
    ("/briefs/{id}/post/write-again", {"replace_my_edits": True}),
)


# --- the fake draft writer and the video files -----------------------------------------------


@dataclass
class FakeDraftWriter:
    """Stands in for the draft job: remembers which briefs it was asked about, waits for
    ``gate`` when given one, then finishes the draft with its text and a cost of 1.2 cents."""

    sessions: SessionFactory
    title: str = "A written title"
    description: str = "A written description."
    numbers_to_check: list[str] = field(default_factory=list)
    gate: threading.Event | None = None
    error: Exception | None = None  # raised instead of finishing the draft
    briefs: list[str] = field(default_factory=list)
    started: threading.Event = field(default_factory=threading.Event)
    # Set once the writer has tried to save its draft; ``save_results`` says whether it took.
    tried_to_save: threading.Event = field(default_factory=threading.Event)
    save_results: list[bool] = field(default_factory=list)

    def __call__(self, brief_id: str) -> None:
        with self.sessions() as session:
            post = get_post_for_brief(session, brief_id)
        assert post is not None
        draft_started_at = post.updated_at  # what the real job reads first, to know its draft
        self.briefs.append(brief_id)
        self.started.set()
        if self.gate is not None:
            self.gate.wait(timeout=10)
        if self.error is not None:
            raise self.error
        with self.sessions() as session:
            saved = finish_draft(
                session,
                brief_id,
                draft_started_at=draft_started_at,
                title=self.title,
                description=self.description,
                numbers_to_check=self.numbers_to_check,
                cost_usd=0.012,
                langfuse_trace_id="trace-fake",
            )
        self.save_results.append(saved)
        self.tried_to_save.set()


def make_media_file(folder: Path, name: str, size: str) -> Path:
    """A real one-second mp4 made with ffmpeg, ``size`` like "360x640"."""
    path = folder / name
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color=c=black:s={size}:d=1",
            "-pix_fmt", "yuv420p", "-y", str(path),
        ],
        check=True,
    )  # fmt: skip
    return path


@pytest.fixture(scope="session")
def vertical_video_file(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_media_file(tmp_path_factory.mktemp("posts"), "vertical.mp4", "360x640")


@pytest.fixture(scope="session")
def landscape_video_file(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_media_file(tmp_path_factory.mktemp("posts"), "landscape.mp4", "640x360")


def finished_video_brief(
    session: Session, *, credits: list[object] | None = None, video_path: Path | None = None
) -> str:
    """A brief with a finished video, with the given credits and file path on its row."""
    brief_id = make_finished_video(session)
    session.execute(
        sa.text(
            "UPDATE videos SET credits = CAST(:credits AS jsonb), video_path = :path "
            "WHERE brief_id = :id"
        ),
        {
            "credits": json.dumps(CC_BY_CREDITS if credits is None else credits),
            "path": str(video_path or "/gone/video.mp4"),
            "id": brief_id,
        },
    )
    session.commit()
    return brief_id


@dataclass
class PostHarness:
    """A running app with the fake draft writer, and helpers to read what it saved."""

    harness: Harness
    writer: FakeDraftWriter

    def open(self, brief_id: str, board_address: str = BOARD) -> httpx2.Response:
        return self.harness.simone.post(
            f"/briefs/{brief_id}/post/open", json={"board_address": board_address}
        )

    def connect(self) -> None:
        """Log in to the pretend Google, as the owner has done once."""
        assert log_in(self.harness).status_code == 303

    def post(self, brief_id: str) -> PostRecord | None:
        self.harness.session.rollback()
        return get_post_for_brief(self.harness.session, brief_id)

    def count_posts(self) -> int:
        self.harness.session.rollback()
        return int(self.harness.session.execute(sa.text("SELECT count(*) FROM posts")).scalar_one())

    def wait_for_draft(self, brief_id: str, status: str = "ready") -> None:
        def draft_has_status() -> bool:
            post = self.post(brief_id)
            return post is not None and post.draft_status == status

        assert wait_until(draft_has_status)

    def get_post_reply(self, brief_id: str) -> dict[str, object]:
        reply = self.harness.simone.get(f"/briefs/{brief_id}/post")
        assert reply.status_code == 200
        body: dict[str, object] = reply.json()
        return body

    def ready_post(
        self, *, credits: list[object] | None = None, video_path: Path | None = None
    ) -> str:
        """Connect, press Publish on a finished video and wait for its first draft."""
        self.connect()
        brief_id = finished_video_brief(
            self.harness.session, credits=credits, video_path=video_path
        )
        assert self.open(brief_id).status_code == 200
        self.wait_for_draft(brief_id)
        return brief_id

    def save_login_google_will_judge(self) -> None:
        """A saved login, without logging in, for the tests that need Google to be asked."""
        save_connected_account(
            self.harness.session,
            platform="youtube",
            channel_id="UC1",
            channel_title="subspace",
            channel_handle="@example_channel",
            refresh_token="saved-token",
            login_expires_at=None,
        )


PostHarnessStarter = Callable[[Mapping[str, str] | None, httpx2.BaseTransport | None], PostHarness]


@pytest.fixture
def post_harness_builder(
    harness_builder: HarnessBuilder, migrated_engine: sa.Engine
) -> PostHarnessStarter:
    def start(
        settings_changes: Mapping[str, str] | None = None,
        other_transport: httpx2.BaseTransport | None = None,
    ) -> PostHarness:
        writer = FakeDraftWriter(session_factory(migrated_engine))
        harness = harness_builder.start(settings_changes, other_transport, post_draft_writer=writer)
        return PostHarness(harness, writer)

    return start


@pytest.fixture
def ph(post_harness_builder: PostHarnessStarter) -> PostHarness:
    return post_harness_builder(None, None)


# --- Publish: the happy path -----------------------------------------------------------------


def test_publish_with_a_working_login_makes_the_post_and_queues_one_draft(ph: PostHarness) -> None:
    ph.connect()
    brief_id = finished_video_brief(ph.harness.session)

    reply = ph.open(brief_id)

    assert reply.status_code == 200
    assert reply.json() == {"outcome": "ready", "login_url": None}
    ph.wait_for_draft(brief_id)
    assert ph.writer.briefs == [brief_id]
    post = ph.post(brief_id)
    assert post is not None
    assert (post.title, post.description) == ("A written title", "A written description.")
    assert post.credits_line == CC_BY_CREDITS_LINE
    assert post.has_ai_content is True


def test_the_post_starts_with_the_topic_as_title_and_the_credits_line_before_any_draft(
    ph: PostHarness,
) -> None:
    ph.connect()
    gate = threading.Event()
    ph.writer.gate = gate
    brief_id = finished_video_brief(ph.harness.session)
    try:
        assert ph.open(brief_id).status_code == 200
        assert ph.writer.started.wait(timeout=5)
        body = ph.get_post_reply(brief_id)
        card = ph.harness.simone.get(f"/briefs/{brief_id}").json()["card"]
    finally:
        gate.set()
    assert body["draft_status"] == "writing"
    assert body["title"] == "why cats"
    assert body["description"] == ""
    assert body["credits_line"] == CC_BY_CREDITS_LINE
    assert card["is_writing_post"] is True


def test_a_video_with_no_cc_by_picture_gets_no_credits_line(ph: PostHarness) -> None:
    brief_id = ph.ready_post(credits=NO_CC_BY_CREDITS)
    body = ph.get_post_reply(brief_id)
    assert body["credits_line"] is None
    assert body["has_ai_content"] is False


def test_a_topic_with_angle_brackets_and_a_long_topic_become_a_clean_title(
    ph: PostHarness,
) -> None:
    ph.connect()
    brief_id = finished_video_brief(ph.harness.session)
    topic = "why <b>cats</b> purr " + "meow " * 30
    ph.harness.session.execute(
        sa.text("UPDATE briefs SET topic = :topic WHERE id = :id"), {"topic": topic, "id": brief_id}
    )
    ph.harness.session.commit()
    gate = threading.Event()
    ph.writer.gate = gate
    try:
        assert ph.open(brief_id).status_code == 200
        title = str(ph.get_post_reply(brief_id)["title"])
    finally:
        gate.set()
    assert len(title) <= 100
    assert "<" not in title and ">" not in title
    assert title.startswith("why bcats/b purr meow")


@pytest.mark.parametrize(
    ("topic", "expected_title"),
    [
        ("How #MeToo changed Hollywood", "How #MeToo changed Hollywood"),
        ("<>", "Untitled video"),
    ],
)
def test_the_starting_title_keeps_hashtag_words_and_is_never_empty(
    ph: PostHarness, topic: str, expected_title: str
) -> None:
    ph.connect()
    brief_id = finished_video_brief(ph.harness.session)
    ph.harness.session.execute(
        sa.text("UPDATE briefs SET topic = :topic WHERE id = :id"), {"topic": topic, "id": brief_id}
    )
    ph.harness.session.commit()
    gate = threading.Event()
    ph.writer.gate = gate
    try:
        assert ph.open(brief_id).status_code == 200
        title = str(ph.get_post_reply(brief_id)["title"])
    finally:
        gate.set()
    assert title == expected_title


def test_pressing_publish_again_makes_no_second_post_or_draft(ph: PostHarness) -> None:
    brief_id = ph.ready_post()

    reply = ph.open(brief_id)

    assert reply.json() == {"outcome": "ready", "login_url": None}
    assert ph.count_posts() == 1
    assert ph.writer.briefs == [brief_id]


def test_two_presses_of_publish_at_once_make_one_post_and_one_draft_job(ph: PostHarness) -> None:
    ph.connect()
    brief_id = finished_video_brief(ph.harness.session)

    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda _: ph.open(brief_id), range(2)))

    assert [reply.status_code for reply in replies] == [200, 200]
    ph.wait_for_draft(brief_id)
    assert ph.count_posts() == 1
    assert ph.writer.briefs == [brief_id]


def test_publish_after_the_draft_failed_makes_nothing_new_and_queues_no_draft(
    ph: PostHarness, migrated_engine: sa.Engine
) -> None:
    brief_id = ph.ready_post()
    with session_factory(migrated_engine)() as other:
        other.execute(
            sa.text("UPDATE posts SET draft_status = 'failed', draft_failure_reason = 'Slow'")
        )
        other.commit()

    reply = ph.open(brief_id)

    assert reply.json() == {"outcome": "ready", "login_url": None}
    assert ph.writer.briefs == [brief_id]  # the first draft only: Write again is the owner's
    post = ph.post(brief_id)
    assert post is not None
    assert (post.draft_status, post.draft_failure_reason) == ("failed", "Slow")
    assert ph.count_posts() == 1


# --- Publish when the owner is not logged in ------------------------------------------------


def test_publish_while_disconnected_opens_google_login_and_makes_nothing(ph: PostHarness) -> None:
    brief_id = finished_video_brief(ph.harness.session)

    reply = ph.open(brief_id)

    assert reply.status_code == 200
    body = reply.json()
    assert body["outcome"] == "login_needed"
    assert body["login_url"].startswith(f"{PRETEND_ADDRESS}/o/oauth2/v2/auth?")
    assert CLIENT_SECRET not in body["login_url"]
    assert ph.count_posts() == 0
    assert ph.writer.briefs == []


@pytest.mark.parametrize(
    ("choices", "result"),
    [
        (GoogleChoices(), "connected"),
        (GoogleChoices(decision="cancel"), "cancelled"),
        (GoogleChoices(permissions=("https://www.googleapis.com/auth/youtube.upload",)),
         "permission_missing"),
        (GoogleChoices(long_lived="no"), "no_long_lived_login"),
        (GoogleChoices(account="no_channel"), "no_channel"),
    ],
)  # fmt: skip
def test_every_login_result_returns_to_the_same_video_and_the_return_makes_no_post(
    ph: PostHarness, choices: GoogleChoices, result: str
) -> None:
    brief_id = finished_video_brief(ph.harness.session)
    login_url = ph.open(brief_id).json()["login_url"]

    reply = come_back(ph.harness, google_decides(ph.harness, login_url, choices))

    assert reply.status_code == 303
    assert reply.location == f"{BOARD}/?video={brief_id}&login={result}"
    assert ph.count_posts() == 0
    assert ph.writer.briefs == []


def test_keys_google_refuses_return_to_the_same_video_as_keys_refused(
    post_harness_builder: PostHarnessStarter,
) -> None:
    ph = post_harness_builder({"YOUTUBE_CLIENT_SECRET": WRONG_SECRET_THE_TESTS_SEND}, None)
    brief_id = finished_video_brief(ph.harness.session)
    login_url = ph.open(brief_id).json()["login_url"]

    reply = come_back(ph.harness, google_decides(ph.harness, login_url))

    assert reply.location == f"{BOARD}/?video={brief_id}&login=keys_refused"
    assert ph.count_posts() == 0


def test_a_cancelled_login_makes_nothing_and_publish_still_asks_for_a_login(
    ph: PostHarness,
) -> None:
    brief_id = finished_video_brief(ph.harness.session)
    login_url = ph.open(brief_id).json()["login_url"]
    come_back(ph.harness, google_decides(ph.harness, login_url, GoogleChoices(decision="cancel")))

    assert ph.open(brief_id).json()["outcome"] == "login_needed"
    assert ph.count_posts() == 0
    assert account_now(ph.harness)["state"] == "not_connected"


def test_after_a_successful_login_publish_makes_the_post(ph: PostHarness) -> None:
    brief_id = finished_video_brief(ph.harness.session)
    login_url = ph.open(brief_id).json()["login_url"]
    come_back(ph.harness, google_decides(ph.harness, login_url))

    reply = ph.open(brief_id)

    assert reply.json() == {"outcome": "ready", "login_url": None}
    ph.wait_for_draft(brief_id)


def test_a_different_channel_goes_to_the_connected_accounts_page_where_the_choice_is(
    ph: PostHarness,
) -> None:
    ph.connect()
    ph.harness.now.move_forward(timedelta(days=8))  # the saved login has run out
    brief_id = finished_video_brief(ph.harness.session)
    login_url = ph.open(brief_id).json()["login_url"]

    reply = come_back(
        ph.harness, google_decides(ph.harness, login_url, GoogleChoices(account="second"))
    )

    assert reply.location == f"{BOARD}/?page=connected-accounts&login=other_channel"


def test_a_login_from_the_accounts_page_still_returns_to_the_accounts_page(
    ph: PostHarness,
) -> None:
    reply = log_in(ph.harness)
    assert reply.location == f"{BOARD}/?page=connected-accounts&login=connected"


@pytest.mark.parametrize(
    ("transport", "result"),
    [(RefusingTransport(), "google_unreachable"), (GoogleRefusesTransport(), "google_refused"),
     (BrokenTransport(), "google_refused")],
)  # fmt: skip
def test_a_login_that_fails_on_the_way_back_still_returns_to_the_video(
    post_harness_builder: PostHarnessStarter,
    transport: httpx2.BaseTransport,
    result: str,
) -> None:
    ph = post_harness_builder(None, transport)
    brief_id = finished_video_brief(ph.harness.session)
    login_url = ph.open(brief_id).json()["login_url"]

    reply = come_back(ph.harness, google_decides(ph.harness, login_url))

    assert reply.location == f"{BOARD}/?video={brief_id}&login={result}"


def test_the_way_back_is_built_from_the_stored_id_and_the_allowed_board_address_only(
    ph: PostHarness,
) -> None:
    brief_id = finished_video_brief(ph.harness.session)
    login_url = ph.open(brief_id).json()["login_url"]
    callback_address = google_decides(ph.harness, login_url)
    tampered = callback_address + "&video=b_other&board_address=http://evil.example"

    reply = come_back(ph.harness, tampered)

    assert reply.location == f"{BOARD}/?video={brief_id}&login=connected"


def test_a_saved_login_google_no_longer_accepts_opens_the_login_and_makes_nothing(
    post_harness_builder: PostHarnessStarter,
) -> None:
    ph = post_harness_builder(None, None)
    ph.connect()
    brief_id = finished_video_brief(ph.harness.session)
    ph.harness.session.execute(
        sa.text("UPDATE connected_accounts SET refresh_token = 'not-a-token-google-knows'")
    )
    ph.harness.session.commit()

    reply = ph.open(brief_id)

    assert reply.json()["outcome"] == "login_needed"
    assert ph.count_posts() == 0
    assert account_now(ph.harness)["state"] == "login_ran_out"


def test_publish_with_a_login_that_ran_out_by_the_clock_opens_the_login(ph: PostHarness) -> None:
    log_in(ph.harness, GoogleChoices(lifetime=ONE_DAY_LOGIN))
    ph.harness.now.move_forward(timedelta(days=2))
    brief_id = finished_video_brief(ph.harness.session)

    assert ph.open(brief_id).json()["outcome"] == "login_needed"
    assert ph.count_posts() == 0


# --- Publish: every refusal -----------------------------------------------------------------


def test_a_foreign_website_cannot_press_any_post_button_and_nothing_changes(
    ph: PostHarness,
) -> None:
    brief_id = ph.ready_post()
    before = ph.get_post_reply(brief_id)
    for path, body in THE_THREE_POSTS_BUTTONS:
        reply = ph.harness.simone.post(
            path.format(id=brief_id), json=body, headers={"Origin": "http://evil.example"}
        )
        assert reply.status_code == 403
        assert reply.json() == {"error": FOREIGN_ORIGIN_REFUSED}
    assert ph.get_post_reply(brief_id) == before
    assert ph.writer.briefs == [brief_id]


def test_a_board_address_that_is_not_allowed_is_refused_and_makes_nothing(ph: PostHarness) -> None:
    ph.connect()
    brief_id = finished_video_brief(ph.harness.session)
    reply = ph.open(brief_id, "http://evil.example")
    assert (reply.status_code, reply.json()) == (400, {"error": BOARD_ADDRESS_NOT_ALLOWED})
    assert ph.count_posts() == 0


def test_a_request_with_no_board_address_is_refused_in_plain_words(ph: PostHarness) -> None:
    reply = ph.harness.simone.post("/briefs/b_x/post/open", json={})
    assert (reply.status_code, reply.json()) == (400, {"error": BOARD_ADDRESS_NEEDED})


def test_a_brief_that_does_not_exist_is_404(ph: PostHarness) -> None:
    reply = ph.open("b_missing")
    assert (reply.status_code, reply.json()) == (404, {"error": NOT_FOUND})


def test_a_video_that_is_not_finished_is_409_and_makes_nothing(ph: PostHarness) -> None:
    ph.connect()
    waiting_brief = make_finished_video(ph.harness.session)
    ph.harness.session.execute(
        sa.text(
            "UPDATE videos SET status = 'failed', failed_step = 'voicing', "
            "failure_reason = 'x', folder_path = NULL, video_path = NULL, credits = NULL "
            "WHERE brief_id = :id"
        ),
        {"id": waiting_brief},
    )
    ph.harness.session.commit()

    reply = ph.open(waiting_brief)

    assert (reply.status_code, reply.json()) == (409, {"error": NO_FINISHED_VIDEO})
    assert ph.count_posts() == 0


def test_missing_google_keys_are_409_and_named(post_harness_builder: PostHarnessStarter) -> None:
    ph = post_harness_builder({"YOUTUBE_CLIENT_SECRET": ""}, None)
    brief_id = finished_video_brief(ph.harness.session)
    reply = ph.open(brief_id)
    assert reply.status_code == 409
    assert "YOUTUBE_CLIENT_SECRET" in reply.json()["error"]
    assert ph.count_posts() == 0


def test_the_test_database_without_a_pretend_google_is_409_and_nothing_is_sent(
    post_harness_builder: PostHarnessStarter,
) -> None:
    ph = post_harness_builder({"SIMONE_PRETEND_YOUTUBE_URL": ""}, None)
    brief_id = finished_video_brief(ph.harness.session)
    reply = ph.open(brief_id)
    assert reply.status_code == 409
    assert "simone_test" in reply.json()["error"]
    assert ph.harness.transport.sent_addresses == []


def test_google_that_cannot_be_reached_is_503_and_makes_nothing(
    post_harness_builder: PostHarnessStarter,
) -> None:
    ph = post_harness_builder(None, RefusingTransport())
    brief_id = finished_video_brief(ph.harness.session)
    ph.save_login_google_will_judge()

    reply = ph.open(brief_id)

    assert (reply.status_code, reply.json()) == (503, {"error": GOOGLE_UNREACHABLE})
    assert ph.count_posts() == 0


def test_an_unexpected_error_asking_google_is_503_and_makes_nothing(
    post_harness_builder: PostHarnessStarter,
) -> None:
    ph = post_harness_builder(None, BrokenTransport())
    brief_id = finished_video_brief(ph.harness.session)
    ph.save_login_google_will_judge()

    reply = ph.open(brief_id)

    assert (reply.status_code, reply.json()) == (503, {"error": GOOGLE_UNREACHABLE})
    assert ph.count_posts() == 0


def test_keys_google_refuses_are_503_and_make_nothing(
    post_harness_builder: PostHarnessStarter,
) -> None:
    ph = post_harness_builder({"YOUTUBE_CLIENT_SECRET": WRONG_SECRET_THE_TESTS_SEND}, None)
    brief_id = finished_video_brief(ph.harness.session)
    ph.save_login_google_will_judge()

    reply = ph.open(brief_id)

    assert (reply.status_code, reply.json()) == (
        503,
        {"error": "Google didn't accept the YouTube keys in .env"},
    )
    assert ph.count_posts() == 0


def test_a_server_that_is_not_running_its_pool_is_503_and_makes_nothing_and_asks_google_nothing(
    harness_builder: HarnessBuilder, migrated_engine: sa.Engine, session: Session
) -> None:
    writer = FakeDraftWriter(session_factory(migrated_engine))
    app = create_app(
        settings=harness_builder.settings({}),
        session_factory=session_factory(migrated_engine),
        runner=noop_runner,
        script_writer=noop_script_writer,
        post_draft_writer=writer,
        connected_accounts=ConnectedAccountsDependencies(
            http_client=httpx2.Client(transport=RefusingTransport())
        ),
    )
    brief_id = finished_video_brief(session)
    stopped_server = TestClient(app)  # not started: the worker pool is not there

    reply = stopped_server.post(f"/briefs/{brief_id}/post/open", json={"board_address": BOARD})

    assert (reply.status_code, reply.json()) == (503, {"error": SERVER_IS_STOPPING})
    assert get_post_for_brief(session, brief_id) is None
    assert writer.briefs == []


def test_a_pool_that_stops_after_the_post_was_made_interrupts_the_draft_and_is_503(
    ph: PostHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    ph.connect()
    brief_id = finished_video_brief(ph.harness.session)

    def refuse(*arguments: object, **keyword_arguments: object) -> object:
        raise RuntimeError("cannot schedule new futures after shutdown")

    monkeypatch.setattr(ThreadPoolExecutor, "submit", refuse)
    reply = ph.open(brief_id)

    assert (reply.status_code, reply.json()) == (503, {"error": SERVER_IS_STOPPING})
    post = ph.post(brief_id)
    assert post is not None
    assert (post.draft_status, post.draft_failure_reason) == ("failed", DRAFT_INTERRUPTED_REASON)
    assert post.credits_line == CC_BY_CREDITS_LINE  # the licences are never lost
    assert ph.writer.briefs == []


# --- reading the post -----------------------------------------------------------------------


def test_a_brief_with_no_post_is_404(ph: PostHarness) -> None:
    brief_id = finished_video_brief(ph.harness.session)
    reply = ph.harness.simone.get(f"/briefs/{brief_id}/post")
    assert (reply.status_code, reply.json()) == (404, {"error": NO_POST_YET})
    assert ph.harness.simone.get("/briefs/b_missing/post").status_code == 404


def test_the_post_reply_has_exactly_these_fields(
    ph: PostHarness, vertical_video_file: Path
) -> None:
    brief_id = ph.ready_post(video_path=vertical_video_file)

    body = ph.get_post_reply(brief_id)

    assert set(body) == POST_FIELDS
    assert body == {
        "status": "draft",
        "draft_status": "ready",
        "draft_failure_reason": None,
        "title": "A written title",
        "description": "A written description.",
        "credits_line": CC_BY_CREDITS_LINE,
        "privacy": "public",
        "has_ai_content": True,
        "edited_by_owner": False,
        "numbers_to_check": [],
        "channel_name": "@example_channel",
        "cannot_post_reason": None,
        "posting_failure_reason": None,
        "youtube_address": None,
    }


def test_the_channel_name_is_the_title_when_the_channel_has_no_handle(ph: PostHarness) -> None:
    log_in(ph.harness, GoogleChoices(account="no_handle"))
    brief_id = finished_video_brief(ph.harness.session)
    ph.open(brief_id)
    ph.wait_for_draft(brief_id)
    assert ph.get_post_reply(brief_id)["channel_name"] == "Channel with no handle"


def test_the_channel_name_is_none_after_disconnecting(ph: PostHarness) -> None:
    brief_id = ph.ready_post()
    ph.harness.simone.post("/connected-accounts/youtube/disconnect")
    assert ph.get_post_reply(brief_id)["channel_name"] is None


def test_a_moved_file_says_so_in_place_of_the_final_button(ph: PostHarness) -> None:
    brief_id = ph.ready_post(video_path=Path("/gone/video.mp4"))
    assert ph.get_post_reply(brief_id)["cannot_post_reason"] == (
        "The video file was moved or deleted"
    )


def test_a_landscape_video_cannot_be_posted_as_a_short(
    ph: PostHarness, landscape_video_file: Path
) -> None:
    brief_id = ph.ready_post(video_path=landscape_video_file)
    assert ph.get_post_reply(brief_id)["cannot_post_reason"] == (
        "YouTube Shorts must be vertical or square"
    )


def test_numbers_to_check_lists_only_numbers_still_in_the_title_or_description(
    ph: PostHarness,
) -> None:
    ph.writer.title = "Over 40 lions"
    ph.writer.description = "Born in 1250, and 25 of them."
    ph.writer.numbers_to_check = ["40", "25", "7"]
    brief_id = ph.ready_post()
    assert ph.get_post_reply(brief_id)["numbers_to_check"] == ["40", "25"]

    edited = ph.harness.simone.post(
        f"/briefs/{brief_id}/post/edit",
        json={"title": "Some lions", "description": "Born in 1250."},
    )

    assert edited.json()["numbers_to_check"] == []  # "25" is not in "1250"


# --- editing ---------------------------------------------------------------------------------


def edit(ph: PostHarness, brief_id: str, **changes: object) -> httpx2.Response:
    return ph.harness.simone.post(f"/briefs/{brief_id}/post/edit", json=changes)


def test_an_edit_saves_the_given_fields_and_replies_with_the_post(ph: PostHarness) -> None:
    brief_id = ph.ready_post()

    reply = edit(ph, brief_id, title="Mine", privacy="unlisted")

    assert reply.status_code == 200
    body = reply.json()
    assert (body["title"], body["privacy"], body["description"]) == (
        "Mine",
        "unlisted",
        "A written description.",
    )
    assert body["edited_by_owner"] is True
    assert ph.get_post_reply(brief_id) == body


def test_changing_only_the_privacy_does_not_mark_the_text_as_edited(ph: PostHarness) -> None:
    brief_id = ph.ready_post()
    body = edit(ph, brief_id, privacy="private").json()
    assert (body["privacy"], body["edited_by_owner"]) == ("private", False)


def test_a_title_of_exactly_100_characters_is_saved(ph: PostHarness) -> None:
    brief_id = ph.ready_post()
    assert edit(ph, brief_id, title="x" * 100).status_code == 200


@pytest.mark.parametrize(
    ("changes", "sentence"),
    [
        ({"title": "x" * 101}, TITLE_TOO_LONG),
        ({"title": "   "}, TITLE_IS_EMPTY),
        ({"title": "Why <b> lions"}, ANGLE_BRACKETS_REFUSED),
        ({"description": "More > less"}, ANGLE_BRACKETS_REFUSED),
        ({"privacy": "everyone"}, INVALID_EDIT_REQUEST),
        ({"title": 5}, INVALID_EDIT_REQUEST),
    ],
)
def test_an_edit_that_breaks_a_limit_is_400_in_plain_words_and_changes_nothing(
    ph: PostHarness, changes: dict[str, object], sentence: str
) -> None:
    brief_id = ph.ready_post(credits=NO_CC_BY_CREDITS)
    before = ph.get_post_reply(brief_id)

    reply = edit(ph, brief_id, **changes)

    assert (reply.status_code, reply.json()) == (400, {"error": sentence})
    assert ph.get_post_reply(brief_id) == before


def test_the_description_limit_without_a_credits_line_is_5000(ph: PostHarness) -> None:
    brief_id = ph.ready_post(credits=NO_CC_BY_CREDITS)
    assert edit(ph, brief_id, description="y" * 5000).status_code == 200
    reply = edit(ph, brief_id, description="y" * 5001)
    assert (reply.status_code, reply.json()) == (400, {"error": DESCRIPTION_TOO_LONG})


def test_the_description_limit_counts_the_credits_line_and_its_blank_line(
    ph: PostHarness,
) -> None:
    brief_id = ph.ready_post()
    room = 5000 - len("\n\n") - len(CC_BY_CREDITS_LINE)

    assert edit(ph, brief_id, description="y" * room).status_code == 200
    reply = edit(ph, brief_id, description="y" * (room + 1))

    assert (reply.status_code, reply.json()) == (400, {"error": DESCRIPTION_WITH_CREDITS_TOO_LONG})
    assert ph.get_post_reply(brief_id)["description"] == "y" * room


def test_a_bad_edit_body_is_400_with_the_edit_sentence_not_the_topic_one(ph: PostHarness) -> None:
    brief_id = ph.ready_post()
    reply = ph.harness.simone.post(
        f"/briefs/{brief_id}/post/edit",
        content=b"not json",
        headers={"content-type": "application/json"},
    )
    assert (reply.status_code, reply.json()) == (400, {"error": INVALID_EDIT_REQUEST})


def test_editing_a_post_that_does_not_exist_is_404(ph: PostHarness) -> None:
    brief_id = finished_video_brief(ph.harness.session)
    reply = edit(ph, brief_id, title="Mine")
    assert (reply.status_code, reply.json()) == (404, {"error": NO_POST_YET})


def test_editing_while_a_draft_is_being_written_is_409_and_changes_nothing(
    ph: PostHarness,
) -> None:
    ph.connect()
    gate = threading.Event()
    ph.writer.gate = gate
    brief_id = finished_video_brief(ph.harness.session)
    try:
        ph.open(brief_id)
        assert ph.writer.started.wait(timeout=5)
        reply = edit(ph, brief_id, title="Mine")
        title_while_writing = ph.get_post_reply(brief_id)["title"]
    finally:
        gate.set()
    assert (reply.status_code, reply.json()) == (409, {"error": CANNOT_EDIT_WHILE_WRITING})
    assert title_while_writing == "why cats"


def test_editing_a_post_that_is_no_longer_a_draft_is_409(ph: PostHarness) -> None:
    brief_id = ph.ready_post()
    ph.harness.session.execute(sa.text("UPDATE posts SET status = 'waiting'"))
    ph.harness.session.commit()
    reply = edit(ph, brief_id, title="Mine")
    assert (reply.status_code, reply.json()) == (409, {"error": POST_IS_NOT_A_DRAFT})


# --- write again ----------------------------------------------------------------------------


def write_again(ph: PostHarness, brief_id: str, replace_my_edits: object) -> httpx2.Response:
    return ph.harness.simone.post(
        f"/briefs/{brief_id}/post/write-again", json={"replace_my_edits": replace_my_edits}
    )


def test_write_again_without_edits_starts_a_new_draft_and_the_text_changes_when_it_finishes(
    ph: PostHarness,
) -> None:
    brief_id = ph.ready_post()
    ph.writer.title = "A better title"
    gate = threading.Event()
    ph.writer.gate = gate
    try:
        reply = write_again(ph, brief_id, False)
        assert wait_until(lambda: len(ph.writer.briefs) == 2)
        body_while_writing = ph.get_post_reply(brief_id)
    finally:
        gate.set()

    assert reply.status_code == 202
    assert body_while_writing["draft_status"] == "writing"
    assert body_while_writing["title"] == "A written title"  # the old text stays meanwhile
    assert wait_until(lambda: ph.get_post_reply(brief_id)["title"] == "A better title")
    assert ph.writer.briefs == [brief_id, brief_id]


def test_a_new_draft_adds_its_cost_to_the_card_and_the_video(ph: PostHarness) -> None:
    brief_id = ph.ready_post()
    before = ph.harness.simone.get(f"/briefs/{brief_id}").json()
    assert write_again(ph, brief_id, False).status_code == 202
    assert wait_until(lambda: len(ph.writer.briefs) == 2)
    ph.wait_for_draft(brief_id)

    after = ph.harness.simone.get(f"/briefs/{brief_id}").json()

    assert after["card"]["video_cost_usd"] == pytest.approx(
        before["card"]["video_cost_usd"] + 0.012
    )
    assert after["video"]["cost_usd"] == pytest.approx(before["video"]["cost_usd"] + 0.012)
    # 0.10 for the video plus the drafts, added as exact decimals: no float noise.
    assert before["video"]["cost_openrouter_usd"] == 0.112
    assert after["video"]["cost_openrouter_usd"] == 0.124
    assert after["card"]["video_cost_usd"] == pytest.approx(after["video"]["cost_usd"])
    assert after["card"]["is_writing_post"] is False


def test_the_card_and_the_panel_show_the_same_cost_at_a_half_cent_boundary(
    ph: PostHarness,
) -> None:
    brief_id = ph.ready_post()
    # 0.0049 for the video plus 0.000051 for the drafts is 0.004951: a cent's half, once rounded
    # to the four decimals the panel keeps. Rounded to cents first it would be 0.00; after, 0.01.
    ph.harness.session.execute(
        sa.text(
            "UPDATE videos SET cost_usd = 0.0049, cost_anthropic_usd = 0, "
            "cost_openrouter_usd = 0.0049 WHERE brief_id = :id"
        ),
        {"id": brief_id},
    )
    ph.harness.session.execute(
        sa.text(
            "UPDATE posts SET draft_cost_usd = 0.000051 "
            "WHERE video_id = (SELECT id FROM videos WHERE brief_id = :id)"
        ),
        {"id": brief_id},
    )
    ph.harness.session.commit()

    body = ph.harness.simone.get(f"/briefs/{brief_id}").json()
    listed = ph.harness.simone.get("/briefs").json()["items"]

    assert body["card"]["video_cost_usd"] == body["video"]["cost_usd"] == 0.005
    assert [item["card"]["video_cost_usd"] for item in listed if item["id"] == brief_id] == [0.005]


def test_the_cost_of_a_video_with_no_post_is_unchanged(ph: PostHarness) -> None:
    brief_id = finished_video_brief(ph.harness.session)
    body = ph.harness.simone.get(f"/briefs/{brief_id}").json()
    assert body["card"]["video_cost_usd"] == pytest.approx(body["video"]["cost_usd"])
    assert body["card"]["is_writing_post"] is False


def test_write_again_over_the_owners_edits_needs_consent(ph: PostHarness) -> None:
    brief_id = ph.ready_post()
    edit(ph, brief_id, title="Mine")

    refused = write_again(ph, brief_id, False)

    assert (refused.status_code, refused.json()) == (409, {"error": EDITS_NEED_CONSENT})
    assert ph.writer.briefs == [brief_id]
    assert ph.get_post_reply(brief_id)["title"] == "Mine"

    ph.writer.title = "Fresh"
    assert write_again(ph, brief_id, True).status_code == 202
    assert wait_until(lambda: ph.get_post_reply(brief_id)["title"] == "Fresh")
    assert ph.get_post_reply(brief_id)["edited_by_owner"] is False


def test_write_again_while_writing_is_409(ph: PostHarness) -> None:
    ph.connect()
    gate = threading.Event()
    ph.writer.gate = gate
    brief_id = finished_video_brief(ph.harness.session)
    try:
        ph.open(brief_id)
        assert ph.writer.started.wait(timeout=5)
        reply = write_again(ph, brief_id, True)
    finally:
        gate.set()
    assert (reply.status_code, reply.json()) == (409, {"error": ALREADY_WRITING_A_DRAFT})


def test_write_again_after_a_failed_draft_works_and_needs_no_consent_for_the_fallback_text(
    ph: PostHarness,
) -> None:
    brief_id = ph.ready_post()
    ph.harness.session.execute(
        sa.text("UPDATE posts SET draft_status = 'failed', draft_failure_reason = 'x'")
    )
    ph.harness.session.commit()
    assert write_again(ph, brief_id, False).status_code == 202


def test_write_again_for_a_missing_post_is_404_and_for_a_non_draft_is_409(ph: PostHarness) -> None:
    brief_id = finished_video_brief(ph.harness.session)
    reply = write_again(ph, brief_id, True)
    assert (reply.status_code, reply.json()) == (404, {"error": NO_POST_YET})

    ready_brief = ph.ready_post()
    ph.harness.session.execute(sa.text("UPDATE posts SET status = 'waiting'"))
    ph.harness.session.commit()
    reply = write_again(ph, ready_brief, True)
    assert (reply.status_code, reply.json()) == (409, {"error": POST_IS_NOT_A_DRAFT})


def test_a_write_again_body_that_is_not_understood_is_400_with_its_own_sentence(
    ph: PostHarness,
) -> None:
    brief_id = ph.ready_post()
    reply = ph.harness.simone.post(f"/briefs/{brief_id}/post/write-again", json={})
    assert (reply.status_code, reply.json()) == (400, {"error": INVALID_WRITE_AGAIN_REQUEST})


def test_write_again_when_the_pool_has_stopped_interrupts_the_draft_and_is_503(
    ph: PostHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    brief_id = ph.ready_post()

    def refuse(*arguments: object, **keyword_arguments: object) -> object:
        raise RuntimeError("cannot schedule new futures after shutdown")

    monkeypatch.setattr(ThreadPoolExecutor, "submit", refuse)
    reply = write_again(ph, brief_id, False)

    assert (reply.status_code, reply.json()) == (503, {"error": SERVER_IS_STOPPING})
    post = ph.post(brief_id)
    assert post is not None
    assert (post.draft_status, post.draft_failure_reason) == ("failed", DRAFT_INTERRUPTED_REASON)
    assert post.title == "A written title"  # the old text stays


def test_a_draft_writer_that_crashes_fails_the_draft_with_something_went_wrong(
    ph: PostHarness,
) -> None:
    ph.connect()
    ph.writer.error = RuntimeError("secret detail")
    brief_id = finished_video_brief(ph.harness.session)

    assert ph.open(brief_id).status_code == 200

    ph.wait_for_draft(brief_id, "failed")
    post = ph.post(brief_id)
    assert post is not None
    assert post.draft_failure_reason == "Something went wrong"
    assert post.title == "why cats"
    assert post.credits_line == CC_BY_CREDITS_LINE


# --- startup and shutdown -------------------------------------------------------------------


def test_startup_marks_a_draft_still_writing_as_interrupted(
    post_harness_builder: PostHarnessStarter, session: Session
) -> None:
    brief_id = make_finished_video(session)
    make_post_for_finished_video(
        session, brief_id, title="why cats", credits_line="Photos edited.", has_ai_content=False
    )

    ph = post_harness_builder(None, None)

    post = ph.post(brief_id)
    assert post is not None
    assert (post.draft_status, post.draft_failure_reason) == ("failed", DRAFT_INTERRUPTED_REASON)
    assert post.credits_line == "Photos edited."
    assert ph.writer.briefs == []


def test_shutdown_interrupts_a_queued_draft_and_a_running_draft_still_finishes(
    migrated_engine: sa.Engine, test_database_url: str, session: Session
) -> None:
    gate = threading.Event()
    writer = FakeDraftWriter(session_factory(migrated_engine), gate=gate)
    first_brief = finished_video_brief(session)
    second_brief = finished_video_brief(session)
    release_soon = threading.Timer(0.5, gate.set)
    try:
        with ExitStack() as own_stack:
            builder = HarnessBuilder(migrated_engine, test_database_url, session, own_stack)
            ph = PostHarness(
                builder.start({"SIMONE_MAX_CONCURRENT_RUNS": "1"}, None, post_draft_writer=writer),
                writer,
            )
            ph.connect()
            assert ph.open(first_brief).status_code == 200
            assert writer.started.wait(timeout=5)
            assert ph.open(second_brief).status_code == 200  # queued behind the first
            release_soon.start()  # the running draft finishes only after shutdown has begun
    finally:
        gate.set()
        release_soon.cancel()
    session.rollback()
    first = get_post_for_brief(session, first_brief)
    second = get_post_for_brief(session, second_brief)
    assert first is not None and second is not None
    assert first.draft_status == "ready"
    assert (second.draft_status, second.draft_failure_reason) == (
        "failed",
        DRAFT_INTERRUPTED_REASON,
    )
    assert writer.briefs == [first_brief]


def test_a_draft_that_finishes_after_it_was_interrupted_changes_nothing(
    ph: PostHarness, migrated_engine: sa.Engine
) -> None:
    ph.connect()
    gate = threading.Event()
    ph.writer.gate = gate
    brief_id = finished_video_brief(ph.harness.session)
    try:
        ph.open(brief_id)
        assert ph.writer.started.wait(timeout=5)
        with session_factory(migrated_engine)() as other:
            fail_draft(other, brief_id, reason=DRAFT_INTERRUPTED_REASON, cost_usd=0.0)
    finally:
        gate.set()
    assert ph.writer.tried_to_save.wait(timeout=5)  # the released writer has really tried
    assert ph.writer.save_results == [False]
    post = ph.post(brief_id)
    assert post is not None
    assert (post.draft_status, post.draft_failure_reason) == ("failed", DRAFT_INTERRUPTED_REASON)
    assert (post.title, post.description) == ("why cats", "")
    assert post.draft_cost_usd == 0


def test_a_draft_that_finishes_after_a_newer_draft_started_changes_nothing(
    ph: PostHarness, migrated_engine: sa.Engine
) -> None:
    ph.connect()
    old_writer_gate = threading.Event()
    ph.writer.gate = old_writer_gate
    brief_id = finished_video_brief(ph.harness.session)
    try:
        ph.open(brief_id)
        assert ph.writer.started.wait(timeout=5)
        with session_factory(migrated_engine)() as other:
            assert interrupt_writing_draft_for_brief(other, brief_id)  # the first draft is cut off
            assert start_another_draft(other, brief_id, replace_owner_edits=True) == "started"
    finally:
        old_writer_gate.set()
    assert ph.writer.tried_to_save.wait(timeout=5)  # the older draft's writer has really tried
    assert ph.writer.save_results == [False]
    post = ph.post(brief_id)
    assert post is not None
    assert (post.draft_status, post.title, post.draft_cost_usd) == (
        "writing",
        "why cats",
        Decimal(0),
    )


# --- no token, code or key in any reply or log ----------------------------------------------


@pytest.fixture
def secret_free_logs(caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    caplog.set_level(logging.INFO)
    caplog.set_level(logging.WARNING, logger="httpx")
    remove_filters = install_secret_free_logs(PRETEND_ADDRESS)
    yield
    remove_filters()


def test_no_reply_or_log_holds_a_token_a_code_or_the_secret(
    ph: PostHarness, caplog: pytest.LogCaptureFixture, secret_free_logs: None
) -> None:
    brief_id = finished_video_brief(ph.harness.session)
    opened = ph.open(brief_id)  # disconnected: the login address is the one place a state shows
    callback_address = google_decides(ph.harness, opened.json()["login_url"])
    query = parse_qs(urlsplit(callback_address).query)
    callback = come_back(ph.harness, callback_address)
    published = ph.open(brief_id)
    ph.wait_for_draft(brief_id)
    replies = [
        callback.location,
        callback.body,
        published.text,
        ph.harness.simone.get(f"/briefs/{brief_id}/post").text,
        edit(ph, brief_id, title="Mine").text,
        write_again(ph, brief_id, True).text,
        ph.harness.simone.get(f"/briefs/{brief_id}").text,
    ]
    tokens = re.findall(
        r"pretend-(?:access|refresh)-[\w-]+", " ".join(ph.harness.transport.reply_texts)
    )
    assert tokens
    secrets = [query["code"][0], CLIENT_SECRET, *tokens]
    for reply in replies:
        for secret in (*secrets, query["state"][0]):
            assert secret not in reply
    logged = " ".join(
        f"{record.name} {record.getMessage()} {record.args}" for record in caplog.records
    )
    for secret in (*secrets, query["state"][0], "127.0.0.1:8002"):
        assert secret not in logged
