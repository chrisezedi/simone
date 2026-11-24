"""run_pipeline tests: fakes for LLM, search and clock; a real simone_test database."""

import json
import logging
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from typing import Literal, Protocol

import pytest
import sqlalchemy as sa
from pydantic import BaseModel
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlmodel import Session

from simone.config import PINS
from simone.db.briefs_repo import (
    BriefRecord,
    Origin,
    Pins,
    VerdictRow,
    complete_brief,
    create_running_brief,
    finish_brief,
    get_brief,
)
from simone.db.connection import SessionFactory, session_factory
from simone.llm.errors import ErrorKind, LLMCallError, StepName
from simone.pipeline.extract import ExtractOutput, IdentifiedCandidate
from simone.pipeline.run import PipelineDeps, make_runner, run_pipeline
from simone.pipeline.schemas import Brief
from simone.pipeline.search_stage import SourceDoc
from simone.pipeline.synthesize import SynthOutput
from simone.pipeline.validate import ClaimQuoteVerdict, ValidationResult
from simone.rulebook import RULEBOOK_VERSION, check_name
from simone.search.exa_search import SearchError, SearchHit, SearchResponse
from simone.tracing import JsonValue, RunSpan, Score, Tracer, excerpt
from tests.fake_tracer import RecordingTracer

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


def deps_for(
    factory: SessionFactory, llm: FakeLLM, search: FakeSearch, tracer: Tracer | None = None
) -> PipelineDeps:
    deps = PipelineDeps(llm=llm, search=search, sessions=factory, clock=lambda: NOW, pins=PINS)
    return deps if tracer is None else replace(deps, tracer=tracer)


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


def test_researched_at_and_plan_today_come_from_the_run_start(factory: SessionFactory) -> None:
    brief_id = new_brief(factory)
    calls = 0

    def ticking_clock() -> datetime:
        nonlocal calls
        calls += 1
        return datetime(2026, 11, 24, 23, 59, tzinfo=UTC) + timedelta(minutes=calls)

    llm = FakeLLM()
    deps = replace(
        deps_for(factory, llm, FakeSearch([hit("https://a.com/1", 1)])), clock=ticking_clock
    )
    run_pipeline(brief_id, TOPIC, deps)
    record = load(factory, brief_id)
    assert record.brief is not None
    started = datetime(2026, 11, 25, 0, 0, tzinfo=UTC)  # the first call: 23:59 + 1 minute
    assert record.brief.researched_at == started
    assert "<today>2026-11-25</today>" in llm.users[0]


class CompleteBrief(Protocol):
    def __call__(
        self,
        session: Session,
        brief_id: str,
        *,
        brief: Brief,
        passed: bool,
        verdicts: list[VerdictRow],
        rulebook_version: int,
        pins: Pins,
    ) -> bool: ...


def blip() -> OperationalError:
    return OperationalError("UPDATE briefs", {}, Exception("server closed the connection"))


def flaky_complete(failures: int) -> CompleteBrief:
    remaining = failures

    def wrapper(
        session: Session,
        brief_id: str,
        *,
        brief: Brief,
        passed: bool,
        verdicts: list[VerdictRow],
        rulebook_version: int,
        pins: Pins,
    ) -> bool:
        nonlocal remaining
        if remaining > 0:
            remaining -= 1
            raise blip()
        return complete_brief(
            session, brief_id, brief=brief, passed=passed, verdicts=verdicts,
            rulebook_version=rulebook_version, pins=pins,
        )  # fmt: skip

    return wrapper


def test_final_save_is_retried_once_after_a_database_blip(
    factory: SessionFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("simone.pipeline.run.complete_brief", flaky_complete(1))
    sleeps: list[float] = []
    brief_id = new_brief(factory)
    deps = replace(
        deps_for(factory, FakeLLM(), FakeSearch([hit("https://a.com/1", 1)])),
        sleep=sleeps.append,
        retry_delay=0.5,
    )
    run_pipeline(brief_id, TOPIC, deps)
    assert load(factory, brief_id).status == "complete"
    assert sleeps == [0.5]


def test_final_save_failing_twice_falls_back_to_the_error_path(
    factory: SessionFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("simone.pipeline.run.complete_brief", flaky_complete(2))
    sleeps: list[float] = []
    brief_id = new_brief(factory)
    deps = replace(
        deps_for(factory, FakeLLM(), FakeSearch([hit("https://a.com/1", 1)])),
        sleep=sleeps.append,
    )
    run_pipeline(brief_id, TOPIC, deps)
    record = load(factory, brief_id)
    assert (record.status, record.error_detail) == ("error", "internal: OperationalError")
    assert len(sleeps) == 1


def test_insufficient_save_is_retried_once(
    factory: SessionFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = finish_brief
    calls = 0

    def flaky_finish(
        session: Session,
        brief_id: str,
        *,
        status: Literal["complete", "insufficient", "error"],
        passed: bool | None,
        brief: Brief | None,
        error_detail: str | None,
        rulebook_version: int | None,
        pins: Pins,
    ) -> bool:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise InterfaceError("UPDATE briefs", {}, Exception("connection is closed"))
        return real(
            session, brief_id, status=status, passed=passed, brief=brief,
            error_detail=error_detail, rulebook_version=rulebook_version, pins=pins,
        )  # fmt: skip

    monkeypatch.setattr("simone.pipeline.run.finish_brief", flaky_finish)
    brief_id = new_brief(factory)
    deps = replace(
        deps_for(factory, FakeLLM(claims_per_source=7), FakeSearch([hit("https://a.com/1", 1)])),
        sleep=lambda seconds: None,
    )
    run_pipeline(brief_id, TOPIC, deps)
    record = load(factory, brief_id)
    assert (record.status, record.error_detail) == ("insufficient", "7 verified claims (needs 8)")


def test_run_never_raises_when_every_save_fails(
    factory: SessionFactory, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def always_fail(*args: object, **kwargs: object) -> bool:
        raise blip()

    monkeypatch.setattr("simone.pipeline.run.complete_brief", always_fail)
    monkeypatch.setattr("simone.pipeline.run.finish_brief", always_fail)
    brief_id = new_brief(factory)
    deps = replace(
        deps_for(factory, FakeLLM(), FakeSearch([hit("https://a.com/1", 1)])),
        sleep=lambda seconds: None,
    )
    with caplog.at_level(logging.ERROR):
        run_pipeline(brief_id, TOPIC, deps)
    assert load(factory, brief_id).status == "running"
    assert "could not record the failure" in caplog.text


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
            "S1": LLMCallError("extract", "http", "busy", 503),
            "S2": LLMCallError("extract", "timeout", "slow", None),
        }
    )
    search = FakeSearch([hit("https://a.com/1", 1), hit("https://b.com/1", 2)])
    run_pipeline(brief_id, TOPIC, deps_for(factory, llm, search))
    record = load(factory, brief_id)
    assert (record.status, record.error_detail) == ("error", "openrouter:extract: http (503)")


@pytest.mark.parametrize(
    ("kind", "status", "detail"),
    [
        ("credits", 402, "openrouter:extract: credits (402)"),
        ("auth", 401, "openrouter:extract: auth (401)"),
    ],
)
def test_account_wide_extract_error_aborts_the_run(
    factory: SessionFactory, kind: ErrorKind, status: int, detail: str
) -> None:
    brief_id = new_brief(factory)
    llm = FakeLLM(extract_errors={"S3": LLMCallError("extract", kind, "x", status)})
    search = FakeSearch([hit(f"https://a.com/{n}", n) for n in range(1, 6)])
    run_pipeline(brief_id, TOPIC, deps_for(factory, llm, search))
    record = load(factory, brief_id)
    assert (record.status, record.error_detail) == ("error", detail)
    assert len(llm.extract_users) == 3
    assert llm.synth_users == []


def test_insufficient_detail_lists_why_sources_were_dropped(factory: SessionFactory) -> None:
    brief_id = new_brief(factory)
    failing: dict[str, Exception] = {
        f"S{n}": LLMCallError("extract", "http", "busy", 503) for n in (1, 2, 3)
    }
    llm = FakeLLM(extract_errors=failing, claims_per_source=5)
    search = FakeSearch([hit(f"https://a.com/{n}", n) for n in range(1, 5)])
    run_pipeline(brief_id, TOPIC, deps_for(factory, llm, search))
    record = load(factory, brief_id)
    assert (record.status, record.error_detail) == (
        "insufficient",
        "5 verified claims (needs 8); 3 sources failed: openrouter:extract: http (503)",
    )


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


# --- tracing -------------------------------------------------------------------------------

LONG_BODY = f"Intro. {QUOTE}. Outro. " + "filler words that pad the page out. " * 200


def stored_trace_id(factory: SessionFactory, brief_id: str) -> str | None:
    with factory() as db:
        value: str | None = db.execute(
            sa.text("SELECT langfuse_trace_id FROM briefs WHERE id = :id"), {"id": brief_id}
        ).scalar_one()
    return value


def traced_run(
    factory: SessionFactory,
    llm: FakeLLM,
    search: FakeSearch,
    tracer: RecordingTracer,
    origin: Origin = "api",
) -> str:
    with factory() as db:
        brief_id = create_running_brief(db, topic=TOPIC, origin=origin, forced=False)
    run_pipeline(brief_id, TOPIC, deps_for(factory, llm, search, tracer))
    return brief_id


def two_sources(text: str = BODY) -> FakeSearch:
    return FakeSearch([hit("https://a.com/1", 1, text), hit("https://b.com/1", 2, text)])


def strings_in(value: JsonValue) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [s for item in value for s in strings_in(item)]
    if isinstance(value, dict):
        return [s for item in value.values() for s in strings_in(item)]
    return []


class TestRunTrace:
    def test_complete_run_has_one_chain_root_with_a_child_per_stage(
        self, factory: SessionFactory
    ) -> None:
        tracer = RecordingTracer()
        brief_id = traced_run(factory, FakeLLM(topic_type="current"), two_sources(), tracer)
        root = tracer.root
        assert root is not None
        assert (root.name, root.kind, root.input) == (
            "simone-research-brief", "chain", {"topic": TOPIC},
        )  # fmt: skip
        assert [(c.name, c.kind) for c in root.children] == [
            ("plan-topic", "chain"),
            ("search-sources", "retriever"),
            ("extract-claims", "chain"),
            ("extract-claims", "chain"),
            ("verify-quotes", "guardrail"),
            ("synthesize-brief", "chain"),
            ("validate-brief", "guardrail"),
        ]
        assert all(node.closed and node.error is None for node in root.walk())
        assert tracer.run_args == {"origin": "api", "brief_id": brief_id}
        brief = load(factory, brief_id).brief
        assert brief is not None
        assert root.output == brief.model_dump(mode="json")

    def test_plan_search_and_extract_inputs_and_outputs_are_explicit(
        self, factory: SessionFactory
    ) -> None:
        tracer = RecordingTracer()
        traced_run(factory, FakeLLM(), two_sources(), tracer)
        root = tracer.root
        assert root is not None
        plan = root.child("plan-topic")
        assert plan.input == {"topic": TOPIC, "today": "2026-11-24"}
        assert plan.output == {
            "topic_type": "evergreen", "confidence": "high", "queries": QUERIES,
        }  # fmt: skip
        search = root.child("search-sources")
        assert search.input == {"queries": QUERIES}
        assert search.output == {
            "sources": [
                {"id": "S1", "url": "https://a.com/1", "title": "T https://a.com/1",
                 "publisher": "a.com"},
                {"id": "S2", "url": "https://b.com/1", "title": "T https://b.com/1",
                 "publisher": "b.com"},
            ],
            "cost_dollars": 0.028,
        }  # fmt: skip
        assert search.metadata == {
            "provider": "exa",
            "query_count": 4,
            "source_count": 2,
            "excerpts": {"S1": excerpt(BODY), "S2": excerpt(BODY)},
        }
        extracts = [c for c in root.children if c.name == "extract-claims"]
        assert [c.input for c in extracts] == [
            {"source_id": "S1", "excerpt": excerpt(BODY)},
            {"source_id": "S2", "excerpt": excerpt(BODY)},
        ]
        assert [c.output for c in extracts] == [{"claims": 8}, {"claims": 8}]

    def test_verify_synthesize_and_validate_report_their_results(
        self, factory: SessionFactory
    ) -> None:
        tracer = RecordingTracer()
        traced_run(factory, FakeLLM(), two_sources(), tracer)
        root = tracer.root
        assert root is not None
        all_ids = [f"C{n}" for n in range(1, 17)]
        verify = root.child("verify-quotes")
        assert verify.input == {"claim_ids": all_ids, "source_ids": ["S1", "S2"]}
        assert verify.output == {"verified": 16, "dropped": []}
        synth = root.child("synthesize-brief")
        assert synth.input == {
            "topic": TOPIC, "topic_type": "evergreen", "verified_claim_ids": all_ids,
        }  # fmt: skip
        assert synth.output == {"claims": 8, "key_points": 5, "sources": 1}
        validate = root.child("validate-brief")
        assert validate.input == {"claim_ids": [f"C{n}" for n in range(1, 9)]}
        assert validate.output == {"m1_passed": True, "problems": [], "m3_failed": []}

    def test_dropped_claims_are_reported_with_reasons(self, factory: SessionFactory) -> None:
        tracer = RecordingTracer()
        search = FakeSearch([hit("https://a.com/1", 1), hit("https://b.com/1", 2, "No quote.")])
        traced_run(factory, FakeLLM(claims_per_source=8), search, tracer)
        root = tracer.root
        assert root is not None
        verify = root.child("verify-quotes")
        assert isinstance(verify.output, dict)
        assert verify.output["verified"] == 8
        dropped = verify.output["dropped"]
        assert isinstance(dropped, list)
        assert len(dropped) == 8
        assert dropped[0] == {
            "id": "C9", "source_id": "S2", "reason": "not_found", "quote": QUOTE,
        }  # fmt: skip

    def test_tags_come_from_the_origin_and_the_planned_topic_type(
        self, factory: SessionFactory
    ) -> None:
        tracer = RecordingTracer()
        traced_run(factory, FakeLLM(topic_type="current"), two_sources(), tracer, "experiment")
        assert tracer.tags == ["origin:experiment", "topic_type:current"]
        opened = [e for e in tracer.events if e[0] in ("open", "topic_type")]
        assert (
            opened.index(("topic_type", "current")) == opened.index(("open", "search-sources")) - 1
        )

    def test_trace_id_is_stored_on_the_brief(self, factory: SessionFactory) -> None:
        tracer = RecordingTracer(trace_id="f" * 32)
        brief_id = traced_run(factory, FakeLLM(), two_sources(), tracer)
        assert stored_trace_id(factory, brief_id) == "f" * 32

    def test_no_trace_id_leaves_the_column_empty(self, factory: SessionFactory) -> None:
        tracer = RecordingTracer(trace_id=None)
        brief_id = traced_run(factory, FakeLLM(), two_sources(), tracer)
        assert stored_trace_id(factory, brief_id) is None
        assert load(factory, brief_id).status == "complete"

    def test_no_full_page_text_anywhere_in_the_trace(self, factory: SessionFactory) -> None:
        tracer = RecordingTracer()
        traced_run(factory, FakeLLM(), two_sources(LONG_BODY), tracer)
        root = tracer.root
        assert root is not None
        assert len(LONG_BODY) > 5000
        for node in root.walk():
            if node is root:
                continue  # the root output is the brief, checked below
            blob = json.dumps([node.input, node.output, node.metadata])
            assert LONG_BODY not in blob
            assert all(len(text) <= 520 for text in strings_in([node.input, node.output]))
            assert all(len(text) <= 520 for text in strings_in(list(node.metadata.values())))
        assert LONG_BODY not in json.dumps(root.output)

    def test_failed_extract_source_is_reported_on_its_observation(
        self, factory: SessionFactory
    ) -> None:
        tracer = RecordingTracer()
        llm = FakeLLM(extract_errors={"S1": LLMCallError("extract", "schema", "bad", None)})
        traced_run(factory, llm, two_sources(), tracer)
        root = tracer.root
        assert root is not None
        first, second = [c for c in root.children if c.name == "extract-claims"]
        assert first.output == {"claims": 0, "error": "openrouter:extract: schema (no status)"}
        assert second.output == {"claims": 8}

    def test_insufficient_run_ends_with_status_output(self, factory: SessionFactory) -> None:
        tracer = RecordingTracer()
        search = FakeSearch([hit("https://a.com/1", 1, text=None)])
        traced_run(factory, FakeLLM(), search, tracer)
        root = tracer.root
        assert root is not None
        assert root.output == {"status": "insufficient", "error_detail": "no usable sources"}
        assert root.error is None
        assert tracer.sent == []

    def test_error_run_marks_the_failed_stage_and_the_root(self, factory: SessionFactory) -> None:
        tracer = RecordingTracer()
        llm = FakeLLM(error=LLMCallError("plan", "credits", "no money", 402))
        brief_id = traced_run(factory, llm, FakeSearch([]), tracer)
        root = tracer.root
        assert root is not None
        assert root.output == {"status": "error", "error_detail": "openrouter:plan: credits (402)"}
        assert root.error == "openrouter:plan: credits (402)"
        assert root.child("plan-topic").error == "LLMCallError"
        assert all(node.closed for node in root.walk())
        assert tracer.sent == []
        assert stored_trace_id(factory, brief_id) == "trace-1"

    def test_unexpected_crash_is_traced_without_its_message(self, factory: SessionFactory) -> None:
        tracer = RecordingTracer()
        search = FakeSearch([], error=KeyError("secret detail"))
        traced_run(factory, FakeLLM(), search, tracer)
        root = tracer.root
        assert root is not None
        assert root.output == {"status": "error", "error_detail": "internal: KeyError"}
        assert "secret detail" not in json.dumps(root.output)

    def test_stops_quietly_before_planning_when_brief_is_not_running(
        self, factory: SessionFactory
    ) -> None:
        brief_id = new_brief(factory)
        with factory() as db:
            finish_brief(
                db, brief_id, status="error", passed=None, brief=None,
                error_detail="interrupted", rulebook_version=None, pins=PINS,
            )  # fmt: skip
        tracer = RecordingTracer()
        llm = FakeLLM()
        run_pipeline(brief_id, TOPIC, deps_for(factory, llm, two_sources(), tracer))
        assert llm.users == []
        assert load(factory, brief_id).error_detail == "interrupted"
        assert tracer.sent == []
        assert tracer.root is not None
        assert tracer.root.output == {"status": "stopped", "error_detail": "no longer running"}


class TestRunScores:
    def test_scores_are_sent_once_after_the_commit(self, factory: SessionFactory) -> None:
        brief_id = new_brief(factory)
        seen_at_send: list[tuple[str, bool | None]] = []

        def snapshot() -> None:
            record = load(factory, brief_id)
            seen_at_send.append((record.status, record.passed))

        tracer = RecordingTracer(trace_id="c" * 32, on_scores=snapshot)
        run_pipeline(brief_id, TOPIC, deps_for(factory, FakeLLM(), two_sources(), tracer))
        assert seen_at_send == [("complete", True)]
        assert len(tracer.sent) == 1
        events = tracer.events
        assert events.index(("scores", "c" * 32)) > events.index(("close", "validate-brief"))

    def test_score_names_values_and_comments(self, factory: SessionFactory) -> None:
        tracer = RecordingTracer(trace_id="c" * 32)
        traced_run(factory, FakeLLM(), two_sources(), tracer)
        [(trace_id, scores)] = tracer.sent
        assert trace_id == "c" * 32
        m1 = Score(check_name("M1", "code"), 1.0, "BOOLEAN", None, {}, f"{'c' * 32}-m1")
        m3 = [
            Score(
                check_name("M3", "code"), 1.0, "BOOLEAN", f"C{n}: ok", {"claim_id": f"C{n}"},
                f"{'c' * 32}-m3-C{n}",
            )
            for n in range(1, 9)
        ]  # fmt: skip
        drops = [
            Score(
                "Quote drop rate", 0.0, "NUMERIC", f"{s}: 0 of 8 claims dropped",
                {"source_id": s}, f"{'c' * 32}-drop-{s}",
            )
            for s in ("S1", "S2")
        ]  # fmt: skip
        assert scores == [m1, *m3, *drops]
        assert [s.name for s in scores][:2] == ["Format check", "Quote check"]

    def test_failed_checks_carry_their_reason(self, factory: SessionFactory) -> None:
        llm = FakeLLM(summary_claim_ids=["C99"])
        tracer = RecordingTracer()
        traced_run(factory, llm, FakeSearch([hit("https://a.com/1", 1)]), tracer)
        [(_, scores)] = tracer.sent
        [m1] = [s for s in scores if s.name == "Format check"]
        assert (m1.value, m1.comment) == (0.0, "summary cites C99, which does not exist")

    def test_partial_drop_rate_is_a_numeric_score(self, factory: SessionFactory) -> None:
        tracer = RecordingTracer()
        search = FakeSearch([hit("https://a.com/1", 1), hit("https://b.com/1", 2, "No quote.")])
        traced_run(factory, FakeLLM(), search, tracer)
        [(_, scores)] = tracer.sent
        [s2] = [
            s for s in scores if s.name == "Quote drop rate" and s.metadata["source_id"] == "S2"
        ]
        assert (s2.value, s2.data_type, s2.comment) == (1.0, "NUMERIC", "S2: 8 of 8 claims dropped")

    def test_insufficient_run_still_reports_drop_rates_after_its_commit(
        self, factory: SessionFactory
    ) -> None:
        brief_id = new_brief(factory)
        seen: list[str] = []
        tracer = RecordingTracer(on_scores=lambda: seen.append(load(factory, brief_id).status))
        search = FakeSearch([hit("https://a.com/1", 1, text="A page that never says the quote.")])
        run_pipeline(brief_id, TOPIC, deps_for(factory, FakeLLM(), search, tracer))
        assert seen == ["insufficient"]
        [(_, scores)] = tracer.sent
        assert [(s.name, s.value) for s in scores] == [("Quote drop rate", 1.0)]

    def test_no_scores_without_a_trace_id(self, factory: SessionFactory) -> None:
        tracer = RecordingTracer(trace_id=None)
        traced_run(factory, FakeLLM(), two_sources(), tracer)
        assert tracer.sent == []


class ExplodingTracer:
    """A tracer whose every call raises."""

    def run(
        self, *, topic: str, origin: Origin | None, brief_id: str
    ) -> AbstractContextManager[RunSpan]:
        raise RuntimeError("langfuse is down")

    def send_scores(self, trace_id: str, scores: Sequence[Score]) -> None:
        raise RuntimeError("langfuse is down")


class TestTracerFailures:
    def test_a_tracer_that_always_raises_does_not_change_the_brief(
        self, factory: SessionFactory
    ) -> None:
        brief_id = new_brief(factory)
        run_pipeline(
            brief_id, TOPIC, deps_for(factory, FakeLLM(), two_sources(), ExplodingTracer())
        )
        record = load(factory, brief_id)
        assert (record.status, record.passed, record.error_detail) == ("complete", True, None)

    def test_a_failing_score_send_does_not_change_the_brief(self, factory: SessionFactory) -> None:
        class ScoreFails(RecordingTracer):
            def send_scores(self, trace_id: str, scores: Sequence[Score]) -> None:
                raise RuntimeError("scores down")

        brief_id = new_brief(factory)
        run_pipeline(brief_id, TOPIC, deps_for(factory, FakeLLM(), two_sources(), ScoreFails()))
        assert load(factory, brief_id).status == "complete"
