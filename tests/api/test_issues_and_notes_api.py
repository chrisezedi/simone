"""The board's Move to Issues button (``POST /briefs/{id}/move-to-issues``) and the owner's note
on a card (``PUT /briefs/{id}/note``), on the migrated test database."""

from collections.abc import Iterator
from datetime import datetime

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from core.api.card import CardOut
from core.api.models import INVALID_NOTE_REQUEST, NOTE_TOO_LONG, OWNER_NOTE_MAX_CHARACTERS
from tests.api.test_briefs_api import client_for, wait_until
from tests.api.test_retry_research_api import BriefsOnTestDatabase

BOARD = "http://localhost:5173"


@pytest.fixture
def briefs(session: object, migrated_engine: sa.Engine) -> BriefsOnTestDatabase:
    return BriefsOnTestDatabase(migrated_engine)


@pytest.fixture
def client(briefs: BriefsOnTestDatabase, migrated_engine: sa.Engine) -> Iterator[TestClient]:
    with client_for(migrated_engine) as test_client:
        yield test_client


def card_on_board(client: TestClient, brief_id: str) -> CardOut:
    """The card the board's list shows for ``brief_id`` (what a reload shows)."""
    for item in client.get("/briefs").json()["items"]:
        if item["id"] == brief_id:
            return CardOut.model_validate(item["card"])
    raise AssertionError(f"{brief_id} is not on the board")


def moved_to_issues_at(briefs: BriefsOnTestDatabase, brief_id: str) -> datetime | None:
    with briefs.sessions() as session:
        moved_at: datetime | None = session.execute(
            sa.text("SELECT moved_to_issues_at FROM briefs WHERE id = :id"), {"id": brief_id}
        ).scalar_one()
        return moved_at


class TestMoveToIssues:
    def test_a_failed_card_moves_to_issues_and_stays_there(
        self, briefs: BriefsOnTestDatabase, client: TestClient
    ) -> None:
        brief_id = briefs.failed_checks_brief()
        response = client.post(f"/briefs/{brief_id}/move-to-issues", headers={"Origin": BOARD})
        assert response.status_code == 200
        returned = CardOut.model_validate(response.json())
        assert (returned.column, returned.in_issues, returned.state) == (
            "issues",
            True,
            "failed_checks",
        )
        assert card_on_board(client, brief_id) == returned
        assert client.get(f"/briefs/{brief_id}").json()["card"]["column"] == "issues"

    def test_moving_a_card_already_in_issues_changes_nothing(
        self, briefs: BriefsOnTestDatabase, client: TestClient
    ) -> None:
        brief_id = briefs.passed_brief()
        assert client.post(f"/briefs/{brief_id}/move-to-issues").status_code == 200
        first_moved_at = moved_to_issues_at(briefs, brief_id)
        again = client.post(f"/briefs/{brief_id}/move-to-issues")
        assert again.status_code == 200
        assert again.json()["column"] == "issues"
        assert moved_to_issues_at(briefs, brief_id) == first_moved_at

    def test_an_unknown_brief_is_404(self, client: TestClient) -> None:
        response = client.post("/briefs/b_missing/move-to-issues")
        assert response.status_code == 404
        assert response.json() == {"error": "not found"}

    def test_another_website_cannot_press_it(
        self, briefs: BriefsOnTestDatabase, client: TestClient
    ) -> None:
        brief_id = briefs.failed_checks_brief()
        response = client.post(
            f"/briefs/{brief_id}/move-to-issues", headers={"Origin": "http://evil.example"}
        )
        assert response.status_code == 403
        assert moved_to_issues_at(briefs, brief_id) is None


class TestOwnerNote:
    def test_a_saved_note_is_trimmed_and_kept_on_the_card(
        self, briefs: BriefsOnTestDatabase, client: TestClient
    ) -> None:
        brief_id = briefs.failed_checks_brief()
        response = client.put(
            f"/briefs/{brief_id}/note",
            json={"text": "  Wrong river in the facts \n", "addressed": False},
            headers={"Origin": BOARD},
        )
        assert response.status_code == 200
        assert (response.json()["note"], response.json()["note_addressed"]) == (
            "Wrong river in the facts",
            False,
        )
        card = card_on_board(client, brief_id)
        assert (card.note, card.note_addressed) == ("Wrong river in the facts", False)

    def test_ticking_and_unticking_addressed_is_kept(
        self, briefs: BriefsOnTestDatabase, client: TestClient
    ) -> None:
        brief_id = briefs.passed_brief()
        note = {"text": "Script too long"}
        client.put(f"/briefs/{brief_id}/note", json={**note, "addressed": True})
        assert card_on_board(client, brief_id).note_addressed is True
        client.put(f"/briefs/{brief_id}/note", json={**note, "addressed": False})
        card = card_on_board(client, brief_id)
        assert (card.note, card.note_addressed) == ("Script too long", False)

    def test_an_empty_note_clears_the_note_and_its_tick(
        self, briefs: BriefsOnTestDatabase, client: TestClient
    ) -> None:
        brief_id = briefs.passed_brief()
        client.put(f"/briefs/{brief_id}/note", json={"text": "Fix this", "addressed": True})
        response = client.put(f"/briefs/{brief_id}/note", json={"text": "   ", "addressed": True})
        assert response.status_code == 200
        card = card_on_board(client, brief_id)
        assert (card.note, card.note_addressed) == (None, False)

    def test_a_note_of_the_longest_length_is_saved(
        self, briefs: BriefsOnTestDatabase, client: TestClient
    ) -> None:
        brief_id = briefs.passed_brief()
        longest = "a" * OWNER_NOTE_MAX_CHARACTERS
        # Spaces around it don't count: the text is trimmed before its length is checked.
        response = client.put(
            f"/briefs/{brief_id}/note", json={"text": f"  {longest} ", "addressed": False}
        )
        assert response.status_code == 200
        assert card_on_board(client, brief_id).note == longest

    def test_a_note_that_is_too_long_is_refused_with_a_plain_sentence(
        self, briefs: BriefsOnTestDatabase, client: TestClient
    ) -> None:
        brief_id = briefs.passed_brief()
        too_long = "a" * (OWNER_NOTE_MAX_CHARACTERS + 1)
        response = client.put(
            f"/briefs/{brief_id}/note", json={"text": too_long, "addressed": False}
        )
        assert response.status_code == 400
        assert response.json() == {"error": NOTE_TOO_LONG}
        assert card_on_board(client, brief_id).note is None

    def test_a_note_without_its_fields_is_refused_with_a_plain_sentence(
        self, briefs: BriefsOnTestDatabase, client: TestClient
    ) -> None:
        brief_id = briefs.passed_brief()
        response = client.put(f"/briefs/{brief_id}/note", json={"addressed": False})
        assert response.status_code == 400
        assert response.json() == {"error": INVALID_NOTE_REQUEST}

    def test_an_unknown_brief_is_404(self, client: TestClient) -> None:
        response = client.put("/briefs/b_missing/note", json={"text": "x", "addressed": False})
        assert response.status_code == 404
        assert response.json() == {"error": "not found"}

    def test_another_website_cannot_write_a_note(
        self, briefs: BriefsOnTestDatabase, client: TestClient
    ) -> None:
        brief_id = briefs.passed_brief()
        response = client.put(
            f"/briefs/{brief_id}/note",
            json={"text": "x", "addressed": False},
            headers={"Origin": "http://evil.example"},
        )
        assert response.status_code == 403
        assert card_on_board(client, brief_id).note is None

    def test_the_board_may_send_a_put(self, client: TestClient) -> None:
        """The browser asks first (a preflight) before a PUT from the board's address."""
        response = client.options(
            "/briefs/b_any/note",
            headers={
                "Origin": BOARD,
                "Access-Control-Request-Method": "PUT",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        assert response.status_code == 200
        assert "PUT" in response.headers["access-control-allow-methods"]


def test_retry_on_a_card_in_issues_keeps_it_in_issues_with_its_note(
    briefs: BriefsOnTestDatabase, migrated_engine: sa.Engine
) -> None:
    failed_id = briefs.couldnt_finish_brief()
    researched: list[str] = []

    def runner(brief_id: str, topic: str) -> None:
        del topic
        researched.append(brief_id)

    with client_for(migrated_engine, runner=runner) as client:
        client.post(f"/briefs/{failed_id}/move-to-issues")
        client.put(f"/briefs/{failed_id}/note", json={"text": "Exa was down", "addressed": True})
        response = client.post(f"/briefs/{failed_id}/retry")
        assert response.status_code == 202
        new_id = response.json()["id"]
        assert wait_until(lambda: researched == [new_id])
        card = card_on_board(client, new_id)
        assert (card.column, card.in_issues, card.note, card.note_addressed) == (
            "issues",
            True,
            "Exa was down",
            True,
        )
    assert moved_to_issues_at(briefs, new_id) == moved_to_issues_at(briefs, failed_id)
