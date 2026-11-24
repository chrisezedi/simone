"""run_pipeline tests: fakes for LLM, search and clock; a real simone_test database."""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime

import pytest
import sqlalchemy as sa
from pydantic import BaseModel
from sqlmodel import Session

from simone.config import PINS
from simone.db.briefs_repo import (
    BriefRecord,
    VerdictRow,
    create_running_brief,
    finish_brief,
    get_brief,
)
from simone.db.connection import SessionFactory, session_factory
from simone.llm.errors import LLMCallError, StepName
from simone.pipeline.extract import ExtractOutput, IdentifiedCandidate
from simone.pipeline.run import PipelineDeps, make_runner, run_pipeline
from simone.pipeline.schemas import Brief
from simone.pipeline.search_stage import SourceDoc
from simone.pipeline.synthesize import SynthOutput
from simone.pipeline.validate import ClaimQuoteVerdict, ValidationResult
from simone.rulebook import RULEBOOK_VERSION
from simone.search.exa_search import SearchError, SearchHit, SearchResponse

NOW = datetime(2026, 11, 24, 9, 30, tzinfo=UTC)
TOPIC = "why we procrastinate"
QUOTE = "one two three four five six seven eight"
BODY = f"Intro. {QUOTE}. Outro."
QUERIES = ["q basics", "q surprise", "q counter", "q recent"]


@dataclass
class FakeLLM:
    topic_type: str = "evergreen"
    error: Exception | None = None
    extract_errors: dict[str, Exception] = field(default_factory=dict)
    users: list[str] = field(default_factory=list)
    extract_users: list[str] = field(default_factory=list)
    claims_per_source: int = 8
    synth_error: Exception | None = None
    synth_ids: list[str] | None = None
    synth_users: list[str] = field(default_factory=list)
    summary_claim_ids: list[str] | None = None
    on_synthesize: Callable[[], None] | None = None

    def structured[T: BaseModel](
        self, step: StepName, *, system: str, user: str, schema: type[T]
    ) -> T:
        del system
        if step == "extract":
            return self._extract(user, schema)
        if step == "synthesize":
            return self._synthesize(user, schema)
        assert step == "plan"
        self.users.append(user)
        if self.error is not None:
            raise self.error
        return schema.model_validate(
            {
                "topic_type": self.topic_type,
                "topic_type_confidence": "high",
                "queries": QUERIES,
            }
        )

    def _synthesize[T: BaseModel](self, user: str, schema: type[T]) -> T:
        assert schema is SynthOutput
        self.synth_users.append(user)
        if self.on_synthesize is not None:
            self.on_synthesize()
        if self.synth_error is not None:
            raise self.synth_error
        ids = self.synth_ids or [f"C{n}" for n in range(1, 9)]
        return schema.model_validate(
            {
                "claim_ids": ids,
                "summary": {"text": "S.", "claim_ids": self.summary_claim_ids or ids[:1]},
                "angle": {"text": "A.", "claim_ids": ids[:1]},
                "key_points": [{"text": "K.", "claim_ids": ids[:1]}] * 5,
                "caveats": [],
                "attributions": [],
            }
        )

    def _extract[T: BaseModel](self, user: str, schema: type[T]) -> T:
        assert schema is ExtractOutput
        self.extract_users.append(user)
        for source_id, error in self.extract_errors.items():
            if f'<source id="{source_id}"' in user:
                raise error
        claim = {"text": "A fact.", "quote": QUOTE, "hedged": False}
        return schema.model_validate({"claims": [claim] * self.claims_per_source})


def hit(url: str, rank: int, text: str | None = BODY) -> SearchHit:
    return SearchHit(
        url=url, title=f"T {url}", author=None, published_date=None, text=text, rank=rank
    )


@dataclass
class FakeSearch:
    hits: list[SearchHit]
    error: Exception | None = None
    asked: list[str] = field(default_factory=list)

    def search(self, query: str) -> SearchResponse:
        self.asked.append(query)
        if self.error is not None:
            raise self.error
        return SearchResponse(self.hits if len(self.asked) == 1 else [], 0.007)


@pytest.fixture
def factory(session: Session, migrated_engine: sa.Engine) -> SessionFactory:
    """Session factory on the test database (the ``session`` fixture empties the tables)."""
    del session
    return session_factory(migrated_engine)


def new_brief(factory: SessionFactory) -> str:
    with factory() as db:
        return create_running_brief(db, topic=TOPIC, origin="api", forced=False)


def load(factory: SessionFactory, brief_id: str) -> BriefRecord:
    with factory() as db:
        record = get_brief(db, brief_id)
    assert record is not None
    return record


def deps_for(factory: SessionFactory, llm: FakeLLM, search: FakeSearch) -> PipelineDeps:
    return PipelineDeps(llm=llm, search=search, sessions=factory, clock=lambda: NOW, pins=PINS)


def test_happy_path_completes_with_validated_brief(factory: SessionFactory) -> None:
    brief_id = new_brief(factory)
    llm = FakeLLM(topic_type="current")
    search = FakeSearch([hit("https://a.com/1", 1), hit("https://b.com/1", 2)])
    run_pipeline(brief_id, TOPIC, deps_for(factory, llm, search))
    record = load(factory, brief_id)
    assert (record.status, record.passed, record.error_detail) == ("complete", True, None)
    assert record.rulebook_version == RULEBOOK_VERSION
    assert record.brief is not None
    assert len(record.brief.claims) == 8
    assert record.topic_type == "current"
    assert record.pins == PINS
    assert search.asked == QUERIES
    assert len(llm.extract_users) == 2
    assert all(f"<topic>{TOPIC}</topic>" in user for user in llm.extract_users)
    assert f"<today>{NOW.date().isoformat()}</today>" in llm.users[0]
    assert date(2026, 11, 24).isoformat() in llm.users[0]
    [synth_user] = llm.synth_users
    assert f"<topic>{TOPIC}</topic>" in synth_user
    assert "2026-11-24" in synth_user


def test_zero_usable_sources_is_insufficient(factory: SessionFactory) -> None:
    brief_id = new_brief(factory)
    search = FakeSearch([hit("https://a.com/1", 1, text=None)])
    run_pipeline(brief_id, TOPIC, deps_for(factory, FakeLLM(), search))
    record = load(factory, brief_id)
    assert (record.status, record.error_detail) == ("insufficient", "no usable sources")
    assert record.topic_type == "evergreen"
    assert record.pins == PINS


def test_llm_error_becomes_error_detail(factory: SessionFactory) -> None:
    brief_id = new_brief(factory)
    llm = FakeLLM(error=LLMCallError("plan", "credits", "no money", 402))
    search = FakeSearch([])
    run_pipeline(brief_id, TOPIC, deps_for(factory, llm, search))
    record = load(factory, brief_id)
    assert (record.status, record.error_detail) == ("error", "openrouter:plan: credits (402)")
    assert search.asked == []


def test_search_error_becomes_error_detail(factory: SessionFactory) -> None:
    brief_id = new_brief(factory)
    search = FakeSearch([], error=SearchError("credits", "out of credits", 402))
    run_pipeline(brief_id, TOPIC, deps_for(factory, FakeLLM(), search))
    record = load(factory, brief_id)
    assert (record.status, record.error_detail) == ("error", "exa: credits (402)")


def test_unexpected_exception_is_logged_and_never_raised(
    factory: SessionFactory, caplog: pytest.LogCaptureFixture
) -> None:
    brief_id = new_brief(factory)
    search = FakeSearch([], error=KeyError("secret detail"))
    with caplog.at_level(logging.ERROR):
        run_pipeline(brief_id, TOPIC, deps_for(factory, FakeLLM(), search))
    record = load(factory, brief_id)
    assert (record.status, record.error_detail) == ("error", "internal: KeyError")
    assert "KeyError" in caplog.text
    assert brief_id in caplog.text


def test_stops_quietly_when_brief_is_no_longer_running(factory: SessionFactory) -> None:
    brief_id = new_brief(factory)
    with factory() as db:
        finish_brief(
            db,
            brief_id,
            status="error",
            passed=None,
            brief=None,
            error_detail="interrupted",
            rulebook_version=None,
            pins=PINS,
        )
    search = FakeSearch([hit("https://a.com/1", 1)])
    run_pipeline(brief_id, TOPIC, deps_for(factory, FakeLLM(), search))
    record = load(factory, brief_id)
    assert record.error_detail == "interrupted"
    assert search.asked == []


def test_make_runner_binds_deps(factory: SessionFactory) -> None:
    brief_id = new_brief(factory)
    runner = make_runner(deps_for(factory, FakeLLM(), FakeSearch([hit("https://a.com/1", 1)])))
    runner(brief_id, TOPIC)
    assert load(factory, brief_id).status == "complete"


def test_failing_source_does_not_fail_the_run(factory: SessionFactory) -> None:
    brief_id = new_brief(factory)
    llm = FakeLLM(extract_errors={"S1": LLMCallError("extract", "schema", "bad", None)})
    search = FakeSearch([hit("https://a.com/1", 1), hit("https://b.com/1", 2)])
    run_pipeline(brief_id, TOPIC, deps_for(factory, llm, search))
    record = load(factory, brief_id)
    assert record.status == "complete"
    assert len(llm.extract_users) == 2


def test_all_sources_failing_extract_is_an_error(factory: SessionFactory) -> None:
    brief_id = new_brief(factory)
    llm = FakeLLM(
        extract_errors={
            "S1": LLMCallError("extract", "credits", "no money", 402),
            "S2": LLMCallError("extract", "timeout", "slow", None),
        }
    )
    search = FakeSearch([hit("https://a.com/1", 1), hit("https://b.com/1", 2)])
    run_pipeline(brief_id, TOPIC, deps_for(factory, llm, search))
    record = load(factory, brief_id)
    assert (record.status, record.error_detail) == ("error", "openrouter:extract: credits (402)")


def test_fewer_than_eight_verified_claims_is_insufficient(factory: SessionFactory) -> None:
    brief_id = new_brief(factory)
    llm = FakeLLM(claims_per_source=7)
    run_pipeline(brief_id, TOPIC, deps_for(factory, llm, FakeSearch([hit("https://a.com/1", 1)])))
    record = load(factory, brief_id)
    assert (record.status, record.error_detail) == ("insufficient", "7 verified claims (needs 8)")


def test_unverifiable_quotes_are_dropped_and_logged(
    factory: SessionFactory, caplog: pytest.LogCaptureFixture
) -> None:
    brief_id = new_brief(factory)
    search = FakeSearch([hit("https://a.com/1", 1, text="A page that never says the quote.")])
    with caplog.at_level(logging.INFO):
        run_pipeline(brief_id, TOPIC, deps_for(factory, FakeLLM(), search))
    record = load(factory, brief_id)
    assert (record.status, record.error_detail) == ("insufficient", "0 verified claims (needs 8)")
    assert "C1" in caplog.text
    assert "not_found" in caplog.text


def test_synthesis_error_becomes_error_detail(factory: SessionFactory) -> None:
    brief_id = new_brief(factory)
    llm = FakeLLM(synth_ids=["C98", "C99"] + [f"C{n}" for n in range(1, 8)])
    run_pipeline(brief_id, TOPIC, deps_for(factory, llm, FakeSearch([hit("https://a.com/1", 1)])))
    record = load(factory, brief_id)
    assert (record.status, record.error_detail) == (
        "error",
        "synthesize: fewer than 8 usable claims",
    )


def test_synthesize_llm_error_becomes_error_detail(factory: SessionFactory) -> None:
    brief_id = new_brief(factory)
    llm = FakeLLM(synth_error=LLMCallError("synthesize", "schema", "bad", None))
    run_pipeline(brief_id, TOPIC, deps_for(factory, llm, FakeSearch([hit("https://a.com/1", 1)])))
    record = load(factory, brief_id)
    assert (record.status, record.error_detail) == (
        "error",
        "openrouter:synthesize: schema (no status)",
    )


def run_one(factory: SessionFactory, llm: FakeLLM) -> tuple[str, BriefRecord]:
    brief_id = new_brief(factory)
    search = FakeSearch([hit("https://a.com/1", 1)])
    run_pipeline(brief_id, TOPIC, deps_for(factory, llm, search))
    return brief_id, load(factory, brief_id)


def test_verdict_rows_are_one_m1_and_one_m3_per_claim(factory: SessionFactory) -> None:
    _, record = run_one(factory, FakeLLM())
    expected = [
        VerdictRow(
            criterion="M1", source="code", claim_id=None, verdict="pass",
            reason=None, rulebook_version=RULEBOOK_VERSION,
        ),
        *[
            VerdictRow(
                criterion="M3", source="code", claim_id=f"C{n}", verdict="pass",
                reason=None, rulebook_version=RULEBOOK_VERSION,
            )
            for n in range(1, 9)
        ],
    ]  # fmt: skip
    assert sorted(record.verdicts, key=lambda v: (v.criterion, v.claim_id or "")) == sorted(
        expected, key=lambda v: (v.criterion, v.claim_id or "")
    )


def test_m1_failure_still_saves_the_brief_with_passed_false(factory: SessionFactory) -> None:
    llm = FakeLLM(summary_claim_ids=["C99"])
    _, record = run_one(factory, llm)
    assert (record.status, record.passed) == ("complete", False)
    assert record.brief is not None
    [m1] = [v for v in record.verdicts if v.criterion == "M1"]
    assert (m1.verdict, m1.claim_id) == ("fail", None)
    assert m1.reason == "summary cites C99, which does not exist"
    assert all(v.verdict == "pass" for v in record.verdicts if v.criterion == "M3")


def test_m3_failure_makes_passed_false(
    factory: SessionFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_validate(
        brief: Brief, *, verified: list[IdentifiedCandidate], sources: list[SourceDoc]
    ) -> ValidationResult:
        del verified, sources
        m3 = [
            ClaimQuoteVerdict(c.id, c.id != "C2", None if c.id != "C2" else "not_found")
            for c in brief.claims
        ]
        return ValidationResult(m1_passed=True, problems=[], m3=m3)

    monkeypatch.setattr("simone.pipeline.run.validate_brief", fake_validate)
    _, record = run_one(factory, FakeLLM())
    assert (record.status, record.passed) == ("complete", False)
    failed = [v for v in record.verdicts if v.verdict == "fail"]
    assert [(v.criterion, v.claim_id, v.reason) for v in failed] == [("M3", "C2", "not_found")]


def test_stops_quietly_when_brief_stops_running_during_synthesize(
    factory: SessionFactory,
) -> None:
    brief_id = new_brief(factory)

    def interrupt() -> None:
        with factory() as db:
            finish_brief(
                db, brief_id, status="error", passed=None, brief=None,
                error_detail="interrupted", rulebook_version=None, pins=PINS,
            )  # fmt: skip

    llm = FakeLLM(on_synthesize=interrupt)
    run_pipeline(brief_id, TOPIC, deps_for(factory, llm, FakeSearch([hit("https://a.com/1", 1)])))
    record = load(factory, brief_id)
    assert (record.status, record.error_detail) == ("error", "interrupted")
    assert record.verdicts == []
    assert record.brief is None
