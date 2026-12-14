"""run_pipeline tests: fakes for LLM, search and clock; a real simone_test database."""

import json
import logging
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from typing import Literal, Protocol

import pytest
import sqlalchemy as sa
from pydantic import BaseModel
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlmodel import Session

from agents.research.pipeline.cross_check import CrossCheckOutput
from agents.research.pipeline.extract import ExtractOutput
from agents.research.pipeline.reflect import ReflectOutput
from agents.research.pipeline.run import PipelineDeps, make_runner, run_pipeline
from agents.research.pipeline.schemas import Brief, GatedBrief
from agents.research.pipeline.steps import BOARD_STEPS, step_for_stage
from agents.research.pipeline.synthesize import SynthOutput
from agents.research.rulebook import RULEBOOK_VERSION, check_name
from agents.research.search.exa_search import SearchError, SearchHit, SearchResponse
from core.api.card import CardOut, card_for
from core.config import JUDGE_TRUE_PROMPT_VERSION, PINS
from core.db.briefs_repo import (
    BriefRecord,
    Judged,
    Origin,
    Pins,
    VerdictRow,
    complete_brief,
    create_running_brief,
    finish_brief,
    get_brief,
    get_source_pages,
    list_briefs,
)
from core.db.connection import SessionFactory, session_factory
from core.llm.errors import ErrorKind, LLMCallError, StepName
from core.prompt_store import FetchedPrompt, PromptUnavailableError
from core.tracing import JsonValue, RunSpan, Score, StageKind, StepScore, Tracer, excerpt
from tests.fake_judges import FakeGate, FakeJudgeLLM, FakeJudgeSearch
from tests.fake_tracer import Node, RecordingRunSpan, RecordingSpan, RecordingTracer

NOW = datetime(2026, 11, 24, 9, 30, tzinfo=UTC)
TOPIC = "why we procrastinate"
QUOTE = "one two three four five six seven eight"
BODY = f"Intro. {QUOTE}. Outro."
QUERIES = ["q basics", "q surprise", "q counter", "q recent"]  # the targeted queries
SCAN_QUERIES = ["scan latest", "scan explained"]
ANGLE_QUESTION = "Why do we put off what matters most?"
SECOND_ANGLE_QUESTION = "How common is procrastination?"  # Simone's second try (feature 2)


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
    cross_groups: list[list[str]] = field(default_factory=list)
    cross_contradictions: list[tuple[list[str], str]] = field(default_factory=list)
    cross_error: Exception | None = None
    cross_users: list[str] = field(default_factory=list)
    # Reflection: one list of problem criteria per reflect call (no entry means no problems).
    reflect_script: list[list[str]] = field(default_factory=list)
    reflect_errors: dict[int, Exception] = field(default_factory=dict)  # by reflect call index
    reflect_users: list[str] = field(default_factory=list)
    # Revisions: per synthesize call index (0 is the first draft).
    synth_ids_by_call: dict[int, list[str]] = field(default_factory=dict)
    summary_ids_by_call: dict[int, list[str]] = field(default_factory=dict)
    synth_errors_by_call: dict[int, Exception] = field(default_factory=dict)
    systems: list[tuple[StepName, str]] = field(default_factory=list)  # every call, in order
    fact_texts: list[str] | None = None  # distinct extracted facts (default: all "A fact.")
    # Angle first: whether the plan model reads the topic as a question, the question Simone
    # picks from the scan, and what each angle step was given.
    is_question: bool = False
    angle_question: str = ANGLE_QUESTION
    on_plan: Callable[[], None] | None = None
    choose_users: list[str] = field(default_factory=list)
    choose_error: Exception | None = None
    target_users: list[str] = field(default_factory=list)
    on_target_queries: Callable[[], None] | None = None
    # A second angle: the question Simone picks when told about the first, and per-question
    # extraction, so one round can come up short and the other not.
    second_angle_question: str = SECOND_ANGLE_QUESTION
    claims_per_source_by_question: dict[str, int] = field(default_factory=dict)
    extract_errors_by_question: dict[str, Exception] = field(default_factory=dict)

    def structured[T: BaseModel](
        self, step: StepName, *, system: str, user: str, schema: type[T]
    ) -> T:
        self.systems.append((step, system))
        if step == "extract":
            return self._extract(user, schema)
        if step == "synthesize":
            return self._synthesize(user, schema)
        if step == "cross_check":
            return self._cross_check(user, schema)
        if step == "reflect":
            return self._reflect(user, schema)
        if step == "choose_angle":
            return self._choose_angle(user, schema)
        if step == "target_queries":
            return self._target_queries(user, schema)
        assert step == "plan"
        return self._plan(user, schema)

    def _choose_angle[T: BaseModel](self, user: str, schema: type[T]) -> T:
        self.choose_users.append(user)
        if self.choose_error is not None:
            raise self.choose_error
        second_try = "<first_angle>" in user
        question = self.second_angle_question if second_try else self.angle_question
        return schema.model_validate({"question": question})

    def _target_queries[T: BaseModel](self, user: str, schema: type[T]) -> T:
        self.target_users.append(user)
        if self.on_target_queries is not None:
            self.on_target_queries()
        return schema.model_validate({"queries": QUERIES})

    def _plan[T: BaseModel](self, user: str, schema: type[T]) -> T:
        self.users.append(user)
        if self.on_plan is not None:
            self.on_plan()
        if self.error is not None:
            raise self.error
        return schema.model_validate(
            {
                "topic_type": self.topic_type,
                "topic_type_confidence": "high",
                "is_question": self.is_question,
                "scan_queries": [] if self.is_question else SCAN_QUERIES,
            }
        )

    def _cross_check[T: BaseModel](self, user: str, schema: type[T]) -> T:
        assert schema is CrossCheckOutput
        self.cross_users.append(user)
        if self.cross_error is not None:
            raise self.cross_error
        return schema.model_validate(
            {
                "source_groups": [],
                "claim_groups": [
                    {"claim_ids": ids, "canonical_claim_id": ids[0]} for ids in self.cross_groups
                ],
                "contradictions": [
                    {"claim_ids": ids, "explanation": why} for ids, why in self.cross_contradictions
                ],
            }
        )

    def _reflect[T: BaseModel](self, user: str, schema: type[T]) -> T:
        assert schema is ReflectOutput
        index = len(self.reflect_users)
        self.reflect_users.append(user)
        if index in self.reflect_errors:
            raise self.reflect_errors[index]
        criteria = self.reflect_script[index] if index < len(self.reflect_script) else []
        # An entry is a criterion ("M4", targets K1) or "criterion:target" (e.g. "M2:C8").
        problems = [
            {
                "criterion": c.split(":")[0],
                "target": c.split(":")[1] if ":" in c else "K1",
                "problem": f"problem {i}",
                "fix": f"fix {i}",
            }
            for i, c in enumerate(criteria, start=1)
        ]
        return schema.model_validate({"problems": problems})

    def _synthesize[T: BaseModel](self, user: str, schema: type[T]) -> T:
        assert schema is SynthOutput
        call = len(self.synth_users)
        self.synth_users.append(user)
        if self.on_synthesize is not None:
            self.on_synthesize()
        if call in self.synth_errors_by_call:
            raise self.synth_errors_by_call[call]
        if self.synth_error is not None:
            raise self.synth_error
        ids = self.synth_ids_by_call.get(call) or self.synth_ids or [f"C{n}" for n in range(1, 9)]
        summary_ids = self.summary_ids_by_call.get(call) or self.summary_claim_ids or ids[:1]
        return schema.model_validate(
            {
                "claim_ids": ids,
                "summary": {"text": "S.", "claim_ids": summary_ids},
                "answer": {"text": "A.", "claim_ids": ids[:1]},
                "key_points": [{"text": "K.", "claim_ids": ids[:1]}] * 5,
                "caveats": [],
                "attributions": [],
                "hook_claim_ids": [],
            }
        )

    def _extract[T: BaseModel](self, user: str, schema: type[T]) -> T:
        assert schema is ExtractOutput
        self.extract_users.append(user)
        for source_id, error in self.extract_errors.items():
            if f'<source id="{source_id}"' in user:
                raise error
        for question, error in self.extract_errors_by_question.items():
            if f"<question>{question}</question>" in user:
                raise error
        count = self.claims_per_source
        for question, count_for_question in self.claims_per_source_by_question.items():
            if f"<question>{question}</question>" in user:
                count = count_for_question
        texts = self.fact_texts or ["A fact."] * count
        claims = [{"text": text, "quote": QUOTE, "hedged": False} for text in texts]
        return schema.model_validate({"claims": claims})


def hit(url: str, rank: int, text: str | None = BODY) -> SearchHit:
    return SearchHit(
        url=url, title=f"T {url}", author=None, published_date=None, text=text, rank=rank
    )


@dataclass
class FakeSearch:
    """Every query gets ``hits`` (the run dedupes them), except the quick scan's queries, which
    get ``scan_hits`` when given."""

    hits: list[SearchHit]
    error: Exception | None = None
    asked: list[str] = field(default_factory=list)
    scan_hits: list[SearchHit] | None = None

    def search(self, query: str) -> SearchResponse:
        self.asked.append(query)
        if self.error is not None:
            raise self.error
        if query in SCAN_QUERIES and self.scan_hits is not None:
            return SearchResponse(self.scan_hits, 0.007)
        return SearchResponse(self.hits, 0.007)


REFLECT_TEXT = "FAKE REFLECT PROMPT\n{{criteria}}\nEND"
REVISE_TEXT = "FAKE REVISE PROMPT"
PLAN_TEXT = "FAKE PLAN ANGLE PROMPT"
CHOOSE_ANGLE_TEXT = "FAKE CHOOSE ANGLE PROMPT"
TARGET_QUERIES_TEXT = "FAKE TARGET QUERIES PROMPT"
EXTRACT_TEXT = "FAKE EXTRACT FOR QUESTION PROMPT"
CROSS_CHECK_TEXT = "FAKE CROSS-CHECK PROMPT"
JUDGE_TEXT = "FAKE JUDGE-TRUE PROMPT v1"
PROMPT_TEXTS = {
    "simone/plan_angle": (2, PLAN_TEXT),
    "simone/choose_angle": (11, CHOOSE_ANGLE_TEXT),
    "simone/target_queries": (13, TARGET_QUERIES_TEXT),
    "simone/extract_for_question": (7, EXTRACT_TEXT),
    "simone/cross_check": (9, CROSS_CHECK_TEXT),
    "simone/reflect": (3, REFLECT_TEXT),
    "simone/revise": (5, REVISE_TEXT),
}


@dataclass
class FakePrompts:
    """Stands in for Langfuse prompt management; the real wording lives in Langfuse."""

    error: PromptUnavailableError | None = None
    fail_name: str | None = None  # with ``error``: only this prompt fails (None: every prompt)
    asked: list[str] = field(default_factory=list)

    versions: list[tuple[str, int]] = field(default_factory=list)  # exact-version fetches

    def get(self, name: str) -> FetchedPrompt:
        self.asked.append(name)
        if self.error is not None and self.fail_name in (None, name):
            raise self.error
        version, text = PROMPT_TEXTS[name]
        return FetchedPrompt(name=name, version=version, text=text)

    def get_version(self, name: str, version: int) -> FetchedPrompt:
        self.asked.append(name)
        self.versions.append((name, version))
        if self.error is not None and self.fail_name in (None, name):
            raise self.error
        assert name == "simone/judge-true"
        return FetchedPrompt(name=name, version=version, text=JUDGE_TEXT)


@pytest.fixture
def factory(session: Session, migrated_engine: sa.Engine) -> SessionFactory:
    """Session factory on the test database (the ``session`` fixture empties the tables)."""
    del session
    return session_factory(migrated_engine)


def new_brief(factory: SessionFactory, origin: Origin = "api") -> str:
    with factory() as db:
        return create_running_brief(db, topic=TOPIC, origin=origin, forced=False)


def load(factory: SessionFactory, brief_id: str) -> BriefRecord:
    with factory() as db:
        record = get_brief(db, brief_id)
    assert record is not None
    return record


def deps_for(
    factory: SessionFactory,
    llm: FakeLLM,
    search: FakeSearch,
    tracer: Tracer | None = None,
    prompts: FakePrompts | None = None,
    gate: FakeGate | None = None,
) -> PipelineDeps:
    deps = PipelineDeps(
        llm=llm,
        search=search,
        sessions=factory,
        clock=lambda: NOW,
        pins=PINS,
        prompts=FakePrompts() if prompts is None else prompts,
        gate=FakeGate() if gate is None else gate,  # judges that pass every fact
    )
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
    assert search.asked == SCAN_QUERIES + QUERIES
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
        brief: Brief | GatedBrief,
        passed: bool,
        verdicts: list[VerdictRow],
        rulebook_version: int,
        pins: Pins,
        judged: Judged | None = None,
    ) -> bool: ...


def blip() -> OperationalError:
    return OperationalError("UPDATE briefs", {}, Exception("server closed the connection"))


def flaky_complete(failures: int) -> CompleteBrief:
    remaining = failures

    def wrapper(
        session: Session,
        brief_id: str,
        *,
        brief: Brief | GatedBrief,
        passed: bool,
        verdicts: list[VerdictRow],
        rulebook_version: int,
        pins: Pins,
        judged: Judged | None = None,
    ) -> bool:
        nonlocal remaining
        if remaining > 0:
            remaining -= 1
            raise blip()
        return complete_brief(
            session, brief_id, brief=brief, passed=passed, verdicts=verdicts,
            rulebook_version=rulebook_version, pins=pins, judged=judged,
        )  # fmt: skip

    return wrapper


def test_final_save_is_retried_once_after_a_database_blip(
    factory: SessionFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agents.research.pipeline.run.complete_brief", flaky_complete(1))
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
    monkeypatch.setattr("agents.research.pipeline.run.complete_brief", flaky_complete(2))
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
        judged: Judged | None = None,
    ) -> bool:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise InterfaceError("UPDATE briefs", {}, Exception("connection is closed"))
        return real(
            session, brief_id, status=status, passed=passed, brief=brief,
            error_detail=error_detail, rulebook_version=rulebook_version, pins=pins,
            judged=judged,
        )  # fmt: skip

    monkeypatch.setattr("agents.research.pipeline.run.finish_brief", flaky_finish)
    brief_id = new_brief(factory)
    deps = replace(
        deps_for(factory, FakeLLM(claims_per_source=7), FakeSearch([hit("https://a.com/1", 1)])),
        sleep=lambda seconds: None,
    )
    run_pipeline(brief_id, TOPIC, deps)
    record = load(factory, brief_id)
    assert (record.status, record.error_detail) == ("insufficient", "7 claims extracted (needs 8)")


def test_run_never_raises_when_every_save_fails(
    factory: SessionFactory, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def always_fail(*args: object, **kwargs: object) -> bool:
        raise blip()

    monkeypatch.setattr("agents.research.pipeline.run.complete_brief", always_fail)
    monkeypatch.setattr("agents.research.pipeline.run.finish_brief", always_fail)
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
    search = FakeSearch([hit("https://a.com/1", 1, text=None)], scan_hits=[hit("https://s.com", 1)])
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


def test_a_prompt_that_cannot_be_fetched_ends_the_run_before_any_paid_call(
    factory: SessionFactory,
) -> None:
    brief_id = new_brief(factory)
    llm = FakeLLM()
    search = FakeSearch([hit("https://a.com/1", 1)])
    prompts = FakePrompts(error=PromptUnavailableError("simone/reflect", "ConnectError"))
    run_pipeline(brief_id, TOPIC, deps_for(factory, llm, search, prompts=prompts))
    record = load(factory, brief_id)
    assert (record.status, record.error_detail) == (
        "error",
        "prompts: could not fetch simone/reflect from Langfuse (ConnectError)",
    )
    assert (llm.systems, search.asked) == ([], [])


@pytest.mark.parametrize(
    "name",
    [
        "simone/plan_angle",
        "simone/choose_angle",
        "simone/target_queries",
        "simone/extract_for_question",
        "simone/cross_check",
        "simone/revise",
        "simone/judge-true",
    ],
)
def test_any_of_the_prompts_failing_ends_the_run_before_any_paid_call(
    factory: SessionFactory, name: str
) -> None:
    brief_id = new_brief(factory)
    llm = FakeLLM()
    search = FakeSearch([hit("https://a.com/1", 1)])
    prompts = FakePrompts(error=PromptUnavailableError(name, "NotFoundError 404"), fail_name=name)
    run_pipeline(brief_id, TOPIC, deps_for(factory, llm, search, prompts=prompts))
    record = load(factory, brief_id)
    assert (record.status, record.error_detail) == (
        "error",
        f"prompts: could not fetch {name} from Langfuse (NotFoundError 404)",
    )
    assert (llm.systems, search.asked) == ([], [])


def test_extract_and_cross_check_use_the_fetched_prompts(factory: SessionFactory) -> None:
    brief_id = new_brief(factory)
    llm = FakeLLM()
    search = FakeSearch([hit("https://a.com/1", 1), hit("https://b.com/1", 2)])
    run_pipeline(brief_id, TOPIC, deps_for(factory, llm, search))
    assert load(factory, brief_id).status == "complete"
    extract_systems = [system for step, system in llm.systems if step == "extract"]
    assert extract_systems == [EXTRACT_TEXT, EXTRACT_TEXT]
    assert [system for step, system in llm.systems if step == "cross_check"] == [CROSS_CHECK_TEXT]


def test_prompts_are_fetched_once_per_run_and_used_by_reflect_and_revise(
    factory: SessionFactory,
) -> None:
    brief_id = new_brief(factory)
    prompts = FakePrompts()
    llm = FakeLLM(reflect_script=[["M4"], []])
    search = FakeSearch([hit("https://a.com/1", 1), hit("https://b.com/1", 2)])
    run_pipeline(brief_id, TOPIC, deps_for(factory, llm, search, prompts=prompts))
    assert load(factory, brief_id).status == "complete"
    assert prompts.asked == [
        "simone/plan_angle",
        "simone/choose_angle",
        "simone/target_queries",
        "simone/extract_for_question",
        "simone/cross_check",
        "simone/reflect",
        "simone/revise",
        "simone/judge-true",
    ]
    assert prompts.versions == [("simone/judge-true", JUDGE_TRUE_PROMPT_VERSION)]
    reflect_systems = [system for step, system in llm.systems if step == "reflect"]
    assert len(reflect_systems) == 2
    for system in reflect_systems:
        assert system.startswith("FAKE REFLECT PROMPT\n- M2 (") and system.endswith("\nEND")
        assert "{{criteria}}" not in system
    synth_systems = [system for step, system in llm.systems if step == "synthesize"]
    assert len(synth_systems) == 2
    assert not synth_systems[0].endswith(REVISE_TEXT)
    assert synth_systems[1].endswith("\n\n" + REVISE_TEXT)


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


def failing_first_session(factory: SessionFactory) -> SessionFactory:
    """A session factory whose first session (the run's origin read) cannot connect."""
    calls = 0

    def sessions() -> Session:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise blip()
        return factory()

    return sessions


def test_an_unreadable_origin_ends_the_brief_as_error_before_any_paid_call(
    factory: SessionFactory, caplog: pytest.LogCaptureFixture
) -> None:
    brief_id = new_brief(factory)
    llm = FakeLLM()
    search = FakeSearch([hit("https://a.com/1", 1)])
    gate = FakeGate()
    tracer = RecordingTracer()
    deps = replace(
        deps_for(factory, llm, search, tracer, gate=gate), sessions=failing_first_session(factory)
    )
    with caplog.at_level(logging.ERROR):
        run_pipeline(brief_id, TOPIC, deps)
    record = load(factory, brief_id)
    assert (record.status, record.error_detail) == (
        "error",
        "could not read where the brief came from",
    )
    assert (llm.systems, search.asked, gate.llm.asked, gate.jev.asked) == ([], [], [], [])
    assert f"could not read where brief {brief_id} came from" in caplog.text
    assert tracer.root is not None
    assert tracer.root.error == "could not read where the brief came from"


def test_a_brief_that_does_not_exist_stops_quietly_not_as_an_unreadable_origin(
    factory: SessionFactory, caplog: pytest.LogCaptureFixture
) -> None:
    tracer = RecordingTracer()
    llm = FakeLLM()
    with caplog.at_level(logging.ERROR):
        run_pipeline("b_missing", TOPIC, deps_for(factory, llm, two_sources(), tracer))
    assert tracer.root is not None
    assert tracer.root.output == {"status": "stopped", "error_detail": "no longer running"}
    assert llm.users == []
    assert "could not read where" not in caplog.text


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


def test_every_page_failing_extract_counts_as_no_usable_sources(factory: SessionFactory) -> None:
    """Angle first (spec): a round in which every page's extract call failed found no usable
    sources. It is a shortfall (``insufficient``), not an error, and the detail says why."""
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
    assert (record.status, record.error_detail) == (
        "insufficient",
        "no usable sources; 2 sources failed: openrouter:extract: http (503), "
        "openrouter:extract: timeout (no status)",
    )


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
        "5 claims extracted (needs 8); 3 sources failed: openrouter:extract: http (503)",
    )


def test_fewer_than_eight_extracted_claims_is_insufficient(factory: SessionFactory) -> None:
    brief_id = new_brief(factory)
    llm = FakeLLM(claims_per_source=7)
    run_pipeline(brief_id, TOPIC, deps_for(factory, llm, FakeSearch([hit("https://a.com/1", 1)])))
    record = load(factory, brief_id)
    assert (record.status, record.error_detail) == ("insufficient", "7 claims extracted (needs 8)")


def test_quotes_not_on_their_page_are_kept_for_the_m2_eval(factory: SessionFactory) -> None:
    """Owner, 2026-11-26: Simone no longer drops claims whose quote isn't on the page (on an API
    brief the gate's grounded judge removes them; an experiment brief skips the gate)."""
    brief_id = new_brief(factory, "experiment")
    search = FakeSearch([hit("https://a.com/1", 1, text="A page that never says the quote.")])
    run_pipeline(brief_id, TOPIC, deps_for(factory, FakeLLM(), search))
    record = load(factory, brief_id)
    assert (record.status, record.passed) == ("complete", True)
    assert record.brief is not None
    assert len(record.brief.claims) == 8


def test_page_text_of_every_source_is_saved(factory: SessionFactory) -> None:
    brief_id = new_brief(factory)
    run_pipeline(brief_id, TOPIC, deps_for(factory, FakeLLM(), two_sources()))
    with factory() as db:
        pages = get_source_pages(db, brief_id)
    assert sorted(pages) == ["S1", "S2"]
    assert QUOTE in pages["S1"].text
    assert pages["S1"].url == "https://a.com/1"


# --- cross-check ---------------------------------------------------------------------------


def test_merged_claims_reach_the_brief_with_one_quote_per_source(
    factory: SessionFactory,
) -> None:
    llm = FakeLLM(cross_groups=[["C1", "C9"]])  # S1's and S2's claim are the same fact
    brief_id = new_brief(factory)
    run_pipeline(brief_id, TOPIC, deps_for(factory, llm, two_sources()))
    record = load(factory, brief_id)
    assert (record.status, record.passed) == ("complete", True)
    assert record.brief is not None
    first = record.brief.claims[0]
    assert (first.id, first.support, first.source_ids) == ("C1", "corroborated", ["S1", "S2"])
    assert [(q.source_id, q.text) for q in first.quotes] == [("S1", QUOTE), ("S2", QUOTE)]
    assert 'support="corroborated"' in llm.synth_users[0]
    assert 'id="C9"' not in llm.synth_users[0]  # merged into C1


def test_same_publisher_copies_do_not_corroborate(factory: SessionFactory) -> None:
    llm = FakeLLM(cross_groups=[["C1", "C9"]])
    search = FakeSearch([hit("https://a.com/1", 1), hit("https://www.a.com/2", 2)])
    brief_id = new_brief(factory)
    run_pipeline(brief_id, TOPIC, deps_for(factory, llm, search))
    record = load(factory, brief_id)
    assert (record.status, record.passed) == ("complete", True)
    assert record.brief is not None
    assert record.brief.claims[0].support == "single_source"


def test_contradiction_becomes_a_caveat_in_the_brief(factory: SessionFactory) -> None:
    llm = FakeLLM(cross_contradictions=[(["C1", "C2"], "They disagree.")])
    brief_id = new_brief(factory)
    run_pipeline(brief_id, TOPIC, deps_for(factory, llm, two_sources()))
    record = load(factory, brief_id)
    assert (record.status, record.passed) == ("complete", True)
    assert record.brief is not None
    assert [(c.text, c.claim_ids) for c in record.brief.caveats] == [
        ("They disagree.", ["C1", "C2"])
    ]
    assert [c.disputed for c in record.brief.claims[:3]] == [True, True, False]


def test_fewer_than_eight_merged_claims_is_insufficient(factory: SessionFactory) -> None:
    brief_id = new_brief(factory)
    llm = FakeLLM(claims_per_source=4, cross_groups=[["C1", "C5"]])  # 8 verified, 7 merged
    run_pipeline(brief_id, TOPIC, deps_for(factory, llm, two_sources()))
    record = load(factory, brief_id)
    assert (record.status, record.error_detail) == (
        "insufficient",
        "7 claims after cross-check (needs 8)",
    )
    assert llm.synth_users == []


def test_insufficient_after_cross_check_lists_dropped_sources(factory: SessionFactory) -> None:
    brief_id = new_brief(factory)
    failing: dict[str, Exception] = {"S3": LLMCallError("extract", "http", "busy", 503)}
    llm = FakeLLM(claims_per_source=4, cross_groups=[["C1", "C5"]], extract_errors=failing)
    search = FakeSearch([hit(f"https://{h}.com/1", n) for n, h in enumerate("abc", start=1)])
    run_pipeline(brief_id, TOPIC, deps_for(factory, llm, search))
    record = load(factory, brief_id)
    assert (record.status, record.error_detail) == (
        "insufficient",
        "7 claims after cross-check (needs 8); 1 sources failed: openrouter:extract: http (503)",
    )


def test_cross_check_llm_error_becomes_error_detail(factory: SessionFactory) -> None:
    brief_id = new_brief(factory)
    llm = FakeLLM(cross_error=LLMCallError("cross_check", "schema", "bad", None))
    run_pipeline(brief_id, TOPIC, deps_for(factory, llm, two_sources()))
    record = load(factory, brief_id)
    assert (record.status, record.error_detail) == (
        "error",
        "openrouter:cross_check: schema (no status)",
    )
    assert llm.synth_users == []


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


def run_one(
    factory: SessionFactory, llm: FakeLLM, origin: Origin = "api"
) -> tuple[str, BriefRecord]:
    brief_id = new_brief(factory, origin)
    search = FakeSearch([hit("https://a.com/1", 1)])
    run_pipeline(brief_id, TOPIC, deps_for(factory, llm, search))
    return brief_id, load(factory, brief_id)


def test_an_experiment_briefs_only_verdict_row_is_m1(factory: SessionFactory) -> None:
    _, record = run_one(factory, FakeLLM(), "experiment")
    assert record.verdicts == [
        VerdictRow(
            criterion="M1", source="code", claim_id=None, verdict="pass",
            reason=None, rulebook_version=RULEBOOK_VERSION,
        )
    ]  # fmt: skip


def test_m1_failure_still_saves_the_brief_with_passed_false(factory: SessionFactory) -> None:
    llm = FakeLLM(summary_claim_ids=["C99"])
    _, record = run_one(factory, llm)
    assert (record.status, record.passed) == ("complete", False)
    assert record.brief is not None
    [m1] = [v for v in record.verdicts if v.criterion == "M1"]
    assert (m1.verdict, m1.claim_id) == ("fail", None)
    assert m1.reason == "summary cites C99, which does not exist"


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


# --- the judges gate ---------------------------------------------------------------------------

TEN_FACTS = [f"fact number {n}" for n in range(1, 11)]
TEN_IDS = [f"C{n}" for n in range(1, 11)]


def gated_run(
    factory: SessionFactory,
    gate: FakeGate,
    *,
    origin: Origin = "api",
    summary_claim_ids: list[str] | None = None,
    prompts: FakePrompts | None = None,
) -> tuple[str, BriefRecord, FakeLLM]:
    brief_id = new_brief(factory, origin)
    llm = FakeLLM(fact_texts=TEN_FACTS, synth_ids=TEN_IDS, summary_claim_ids=summary_claim_ids)
    search = FakeSearch([hit("https://a.com/1", 1)])
    run_pipeline(brief_id, TOPIC, deps_for(factory, llm, search, prompts=prompts, gate=gate))
    return brief_id, load(factory, brief_id), llm


def event_details(factory: SessionFactory, brief_id: str) -> list[tuple[str, JsonValue]]:
    with factory() as db:
        rows = db.execute(
            sa.text("SELECT kind, detail FROM brief_events WHERE brief_id = :id ORDER BY id"),
            {"id": brief_id},
        ).all()
    return [(str(r[0]), r[1]) for r in rows]


def judge_rows(record: BriefRecord, claim_id: str) -> list[VerdictRow]:
    return [v for v in record.verdicts if v.source == "judge" and v.claim_id == claim_id]


class TestJudgesGate:
    def test_an_api_brief_is_saved_gated_with_every_judge_row_and_the_judged_event(
        self, factory: SessionFactory
    ) -> None:
        gate = FakeGate(
            llm=FakeJudgeLLM(verdicts={"fact number 9": "fail", "fact number 10": "unsure"})
        )
        brief_id, record, _ = gated_run(factory, gate, summary_claim_ids=["C9"])
        assert (record.status, record.passed, record.schema_version) == ("complete", True, 4)
        assert record.brief is not None
        assert record.brief.summary is None  # it cited the removed C9
        assert [c.id for c in record.brief.claims] == [i for i in TEN_IDS if i != "C9"]
        assert "fact number 9" not in json.dumps(record.brief.model_dump(mode="json"))
        # One M1 row, then one row per fact per judge, removed facts included.
        assert [(v.criterion, v.source) for v in record.verdicts[:1]] == [("M1", "code")]
        assert len(record.verdicts) == 1 + 2 * 10
        c9 = judge_rows(record, "C9")
        assert [(v.criterion, v.verdict, v.outcome) for v in c9] == [
            ("M2", "pass", "removed"),
            ("M3", "fail", "removed"),
        ]
        m2, m3 = c9
        assert (m2.judge_model, m2.judge_provider, m2.prompt_version) == (
            "typesafe/jev-1.14", None, None,
        )  # fmt: skip
        assert (m3.judge_model, m3.judge_provider, m3.prompt_version) == (
            "anthropic/claude-sonnet-5.5", "anthropic", "simone/judge-true@1",
        )  # fmt: skip
        assert m3.reason == "reason for fact number 9"
        assert m3.judge_sources == [{"url": "https://ev.com", "title": "Ev", "line": "a line"}]
        assert m3.fact == {
            "text": "fact number 9",
            "quotes": [{"source_id": "S1", "text": QUOTE}],
            "source_ids": ["S1"],
        }
        assert {v.outcome for v in judge_rows(record, "C10")} == {"unsure"}
        assert {v.outcome for v in judge_rows(record, "C1")} == {"kept"}
        assert event_details(factory, brief_id) == [
            ("created", None),
            (
                "judged",
                {
                    "judged": 10,
                    "removed": ["C9"],
                    "unsure": ["C10"],
                    "deleted_elements": ["summary"],
                },
            ),
            ("status_changed", {"from": "running", "to": "complete"}),
        ]
        assert record.judged_with is not None
        m3_version = record.judged_with["M3"]
        assert isinstance(m3_version, dict)
        assert m3_version["prompt_version"] == "simone/judge-true@1"
        assert record.pins is not None and "judge_true" in record.pins.steps

    def test_the_gate_runs_the_locked_judge_prompt_on_the_page_text_read_this_run(
        self, factory: SessionFactory
    ) -> None:
        gate = FakeGate()
        gated_run(factory, gate)
        assert gate.prompts == [
            FetchedPrompt(name="simone/judge-true", version=JUDGE_TRUE_PROMPT_VERSION,
                          text=JUDGE_TEXT)
        ]  # fmt: skip
        assert set(gate.llm.systems) == {JUDGE_TEXT}
        assert sorted(gate.llm.asked) == sorted(TEN_FACTS)
        assert sorted(gate.jev.asked) == sorted(TEN_FACTS)  # every quote was found on its page

    def test_an_experiment_brief_skips_the_gate(self, factory: SessionFactory) -> None:
        gate = FakeGate()
        prompts = FakePrompts()
        _, record, _ = gated_run(factory, gate, origin="experiment", prompts=prompts)
        assert (record.status, record.passed, record.schema_version) == ("complete", True, 3)
        assert record.judged_with is None
        assert [(v.criterion, v.source) for v in record.verdicts] == [("M1", "code")]
        assert (gate.prompts, gate.llm.asked) == ([], [])
        assert "simone/judge-true" not in prompts.asked

    def test_an_api_brief_failing_the_format_check_is_not_judged(
        self, factory: SessionFactory
    ) -> None:
        gate = FakeGate()
        _, record, _ = gated_run(factory, gate, summary_claim_ids=["C99"])
        assert (record.status, record.passed, record.schema_version) == ("complete", False, 3)
        assert record.judged_with is None
        assert gate.llm.asked == []

    def test_fewer_than_8_verified_facts_is_insufficient_with_the_judge_rows_saved(
        self, factory: SessionFactory
    ) -> None:
        failing = {"fact number 1": "fail", "fact number 2": "unsure", "fact number 3": "fail"}
        gate = FakeGate(llm=FakeJudgeLLM(verdicts=failing))
        brief_id, record, _ = gated_run(factory, gate)
        assert (record.status, record.error_detail) == ("insufficient", "not enough verified facts")
        assert record.brief is None
        assert len([v for v in record.verdicts if v.source == "judge"]) == 20
        assert {v.outcome for v in judge_rows(record, "C1")} == {"removed"}
        assert record.judged_with is not None
        kinds = [kind for kind, _ in event_details(factory, brief_id)]
        assert kinds == ["created", "judged", "status_changed"]

    def test_a_judge_failure_ends_the_brief_as_error(self, factory: SessionFactory) -> None:
        error = LLMCallError("judge_true", "http", "boom", 502)
        gate = FakeGate(llm=FakeJudgeLLM(errors={"fact number 4": error}))
        _, record, _ = gated_run(factory, gate)
        assert (record.status, record.error_detail) == (
            "error",
            "fact check could not run: openrouter:judge_true: http (502)",
        )
        assert record.brief is None

    def test_a_judge_failure_saves_the_rows_reached_so_far_with_the_error(
        self, factory: SessionFactory
    ) -> None:
        error = LLMCallError("judge_true", "http", "boom", 502)
        gate = FakeGate(llm=FakeJudgeLLM(errors={"fact number 4": error}))
        brief_id, record, _ = gated_run(factory, gate)
        assert record.status == "error"
        # The failing fact: its grounded check finished, its factual check never did.
        assert [(v.criterion, v.verdict, v.outcome) for v in judge_rows(record, "C4")] == [
            ("M2", "pass", None)
        ]
        # Facts judged in parallel before the failure keep both rows and their outcome (which
        # ones depends on timing); facts whose checks never started have none.
        for claim_id in TEN_IDS:
            if claim_id != "C4":
                rows = judge_rows(record, claim_id)
                assert [v.criterion for v in rows] in ([], ["M2", "M3"])
                assert all(v.outcome is not None for v in rows)
        assert record.judged_with is not None  # rows and judge versions, as on insufficient
        events = event_details(factory, brief_id)
        assert [kind for kind, _ in events] == ["created", "judged", "status_changed"]
        assert events[2][1] == {"from": "running", "to": "error"}

    def test_a_judge_failure_is_logged_and_marked_on_the_gate_stage(
        self, factory: SessionFactory, caplog: pytest.LogCaptureFixture
    ) -> None:
        tracer = RecordingTracer()
        brief_id = new_brief(factory)
        llm = FakeLLM(fact_texts=TEN_FACTS, synth_ids=TEN_IDS)
        gate = FakeGate(search=FakeJudgeSearch(error_for_fact="fact number 2"))
        deps = deps_for(factory, llm, FakeSearch([hit("https://a.com/1", 1)]), tracer, gate=gate)
        with caplog.at_level(logging.ERROR):
            run_pipeline(brief_id, TOPIC, deps)
        detail = "fact check could not run: exa: http (500)"
        assert load(factory, brief_id).error_detail == detail
        errors = [r for r in caplog.records if r.levelno == logging.ERROR]
        assert [r.getMessage() for r in errors] == [
            f"judges gate failed for run {brief_id}: {detail}"
        ]
        assert tracer.root is not None
        assert tracer.root.child("judge-facts").error == detail
        assert tracer.root.error == detail

    def test_judging_is_counted_in_the_run_cost(self, factory: SessionFactory) -> None:
        tracer = RecordingTracer()
        brief_id = new_brief(factory)
        llm = FakeLLM(fact_texts=TEN_FACTS, synth_ids=TEN_IDS)
        search = FakeSearch([hit("https://a.com/1", 1)])
        run_pipeline(brief_id, TOPIC, deps_for(factory, llm, search, tracer, gate=FakeGate()))
        assert tracer.root is not None
        cost = tracer.root.metadata["cost_usd"]
        assert isinstance(cost, dict)
        assert cost["jev"] == pytest.approx(0.01)  # only the gate calls Jev
        stage = next(c for c in tracer.root.children if c.name == "judge-facts")
        assert stage.kind == "guardrail"
        assert stage.output == {
            "ending": "passed", "kept": TEN_IDS, "unsure": [], "removed": [],
            "deleted_elements": [], "error_detail": None,
        }  # fmt: skip


def gated_trace(
    factory: SessionFactory,
    gate: FakeGate,
    tracer: RecordingTracer,
    *,
    origin: Origin = "api",
    summary_claim_ids: list[str] | None = None,
) -> str:
    brief_id = new_brief(factory, origin)
    llm = FakeLLM(fact_texts=TEN_FACTS, synth_ids=TEN_IDS, summary_claim_ids=summary_claim_ids)
    search = FakeSearch([hit("https://a.com/1", 1)])
    run_pipeline(brief_id, TOPIC, deps_for(factory, llm, search, tracer, gate=gate))
    return brief_id


def fact_nodes(tracer: RecordingTracer) -> dict[str, Node]:
    assert tracer.root is not None
    return {
        c.name.removeprefix("fact "): c for c in tracer.root.children if c.name.startswith("fact ")
    }


def step_scores_by(tracer: RecordingTracer) -> dict[tuple[str, str], StepScore]:
    """(step id, score name) -> score, over the one step-score send."""
    [(_, scores)] = tracer.step_scores
    return {(s.step_id, s.name): s for s in scores}


class TestGateInLangfuse:
    def test_every_judged_fact_gets_a_step_and_removed_ones_are_marked(
        self, factory: SessionFactory
    ) -> None:
        tracer = RecordingTracer()
        gate = FakeGate(llm=FakeJudgeLLM(verdicts={"fact number 9": "fail"}))
        gated_trace(factory, gate, tracer, summary_claim_ids=["C9"])
        steps = fact_nodes(tracer)
        assert list(steps) == TEN_IDS  # the removed C9 too, in brief order
        c9 = steps["C9"].output
        assert isinstance(c9, dict)
        assert c9["fact"] == "fact number 9"
        assert (c9["outcome"], c9["removed"]) == ("removed", True)
        assert c9["removal_reason"] == "the accuracy check failed it"
        # Quotes name their source from the brief as judged, before anything was removed.
        assert c9["quotes"] == [
            {"source": "S1: a.com, T https://a.com/1", "url": "https://a.com/1", "quote": QUOTE}
        ]
        c1 = steps["C1"].output
        assert isinstance(c1, dict)
        assert (c1["outcome"], c1["removed"]) == ("kept", False)
        assert "removal_reason" not in c1
        assert all(step.kind == "span" and step.closed for step in steps.values())

    def test_a_removed_facts_step_names_a_source_the_gated_brief_dropped(
        self, factory: SessionFactory
    ) -> None:
        # Each source gives ten facts: C1-C10 from S1, C11-C20 from S2. C20 alone cites S2.
        tracer = RecordingTracer()
        brief_id = new_brief(factory)
        llm = FakeLLM(fact_texts=TEN_FACTS, synth_ids=[*TEN_IDS[:9], "C20"])
        gate = FakeGate(llm=FakeJudgeLLM(verdicts={"fact number 10": "fail"}))
        run_pipeline(brief_id, TOPIC, deps_for(factory, llm, two_sources(), tracer, gate=gate))
        record = load(factory, brief_id)
        assert record.brief is not None
        assert [s.id for s in record.brief.sources] == ["S1"]  # S2 was cited only by C20
        c20 = fact_nodes(tracer)["C20"].output
        assert isinstance(c20, dict)
        assert c20["removed"] is True
        assert c20["quotes"] == [
            {"source": "S2: b.com, T https://b.com/1", "url": "https://b.com/1", "quote": QUOTE}
        ]

    def test_the_gates_verdicts_are_scores_on_the_fact_steps_after_the_commit(
        self, factory: SessionFactory
    ) -> None:
        seen: list[str] = []
        brief_id = ""

        def snapshot() -> None:
            seen.append(load(factory, brief_id).status)

        tracer = RecordingTracer(trace_id="c" * 32, on_step_scores=snapshot)
        gate = FakeGate(llm=FakeJudgeLLM(verdicts={"fact number 9": "fail"}))
        brief_id = new_brief(factory)
        llm = FakeLLM(fact_texts=TEN_FACTS, synth_ids=TEN_IDS)
        search = FakeSearch([hit("https://a.com/1", 1)])
        run_pipeline(brief_id, TOPIC, deps_for(factory, llm, search, tracer, gate=gate))
        assert seen == ["complete"]
        [(trace_id, scores)] = tracer.step_scores
        assert trace_id == "c" * 32
        assert len(scores) == 2 * 10
        steps = fact_nodes(tracer)
        by = step_scores_by(tracer)
        c9_step = steps["C9"].step_id
        assert c9_step is not None
        true = by[(c9_step, "judge-true")]
        assert (true.value, true.comment) == ("fail", "reason for fact number 9")
        assert true.score_id == f"{'c' * 32}-C9-judge-true"
        assert true.metadata == {
            "source": "gate",
            "outcome": "removed",
            "judge_model": "anthropic/claude-sonnet-5.5",
            "prompt_version": "simone/judge-true@1",
        }
        grounded = by[(c9_step, "judge-matches-quote")]
        assert grounded.value == "pass"
        assert grounded.score_id == f"{'c' * 32}-C9-judge-matches-quote"
        assert grounded.metadata == {
            "source": "gate",
            "outcome": "removed",
            "judge_model": "typesafe/jev-1.14",
            "prompt_version": None,
        }
        events = tracer.events
        assert events.index(("step_scores", "c" * 32)) > events.index(("close", "fact C10"))
        # The run's own scores are still one send on the trace.
        assert len(tracer.sent) == 1

    def test_a_refused_factual_check_has_no_score_but_its_step_shows_it_removed(
        self, factory: SessionFactory
    ) -> None:
        tracer = RecordingTracer()
        refused = LLMCallError("judge_true", "refusal", "no")
        gate = FakeGate(llm=FakeJudgeLLM(errors={"fact number 3": refused}))
        gated_trace(factory, gate, tracer)
        steps = fact_nodes(tracer)
        c3 = steps["C3"].output
        assert isinstance(c3, dict)
        assert c3["removed"] is True
        c3_step = steps["C3"].step_id
        names = [name for (step, name) in step_scores_by(tracer) if step == c3_step]
        assert names == ["judge-matches-quote"]

    def test_an_insufficient_brief_still_shows_every_judged_fact_with_its_scores(
        self, factory: SessionFactory
    ) -> None:
        seen: list[str] = []
        brief_id = ""
        tracer = RecordingTracer(on_step_scores=lambda: seen.append(load(factory, brief_id).status))
        failing = {"fact number 1": "fail", "fact number 2": "fail", "fact number 3": "fail"}
        gate = FakeGate(llm=FakeJudgeLLM(verdicts=failing))
        brief_id = new_brief(factory)
        llm = FakeLLM(fact_texts=TEN_FACTS, synth_ids=TEN_IDS)
        search = FakeSearch([hit("https://a.com/1", 1)])
        run_pipeline(brief_id, TOPIC, deps_for(factory, llm, search, tracer, gate=gate))
        assert seen == ["insufficient"]
        steps = fact_nodes(tracer)
        assert list(steps) == TEN_IDS
        c1 = steps["C1"].output
        assert isinstance(c1, dict)
        assert c1["removed"] is True
        [(_, scores)] = tracer.step_scores
        assert len(scores) == 2 * 10

    def test_a_gate_error_records_no_fact_steps_or_step_scores(
        self, factory: SessionFactory
    ) -> None:
        tracer = RecordingTracer()
        gate = FakeGate(search=FakeJudgeSearch(error_for_fact="fact number 2"))
        gated_trace(factory, gate, tracer)
        assert fact_nodes(tracer) == {}
        assert tracer.step_scores == []

    def test_an_experiment_brief_keeps_its_plain_fact_steps_and_sends_no_step_scores(
        self, factory: SessionFactory
    ) -> None:
        tracer = RecordingTracer()
        gated_trace(factory, FakeGate(), tracer, origin="experiment")
        steps = fact_nodes(tracer)
        assert list(steps) == TEN_IDS
        c1 = steps["C1"].output
        assert isinstance(c1, dict)
        assert set(c1) == {"fact", "support", "disputed", "hook_potential", "quotes"}
        assert tracer.step_scores == []

    def test_no_step_scores_without_a_trace_id(self, factory: SessionFactory) -> None:
        tracer = RecordingTracer(trace_id=None)
        gated_trace(factory, FakeGate(), tracer)
        assert tracer.step_scores == []

    def test_a_failing_step_score_send_does_not_change_the_brief(
        self, factory: SessionFactory
    ) -> None:
        class StepScoresFail(RecordingTracer):
            def send_step_scores(self, trace_id: str, scores: Sequence[StepScore]) -> None:
                raise RuntimeError("scores down")

        brief_id = gated_trace(factory, FakeGate(), StepScoresFail())
        record = load(factory, brief_id)
        assert (record.status, record.passed) == ("complete", True)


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


def run_metadata(tracer: RecordingTracer) -> dict[str, JsonValue]:
    """The root's reflection metadata, without the run's duration, cost and angle."""
    assert tracer.root is not None
    return {
        k: v
        for k, v in tracer.root.metadata.items()
        if k not in {"duration_seconds", "cost_usd", "angle"}
    }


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
            ("quick-scan", "retriever"),
            ("choose-angle", "chain"),
            ("target-queries", "chain"),
            ("search-sources", "retriever"),
            ("extract-claims", "chain"),
            ("extract-claims", "chain"),
            ("widen-quotes", "chain"),
            ("cross-check-claims", "chain"),
            ("synthesize-brief", "chain"),
            ("reflect-draft", "chain"),
            ("validate-brief", "guardrail"),
            ("judge-facts", "guardrail"),
            *[(f"fact C{n}", "span") for n in range(1, 9)],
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
            "topic_type": "evergreen", "confidence": "high", "is_question": False,
            "scan_queries": SCAN_QUERIES,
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
        widen = root.child("widen-quotes")
        assert widen.input == {"claim_ids": all_ids, "source_ids": ["S1", "S2"]}
        assert widen.output == {"claims": 16, "widened": []}
        synth = root.child("synthesize-brief")
        assert synth.input == {
            "topic": TOPIC, "topic_type": "evergreen", "merged_claim_ids": all_ids,
        }  # fmt: skip
        assert synth.output == {"claims": 8, "key_points": 5, "sources": 1}
        validate = root.child("validate-brief")
        assert validate.input == {"claim_ids": [f"C{n}" for n in range(1, 9)]}
        assert validate.output == {"m1_passed": True, "problems": []}

    def test_cross_check_reports_its_counts(self, factory: SessionFactory) -> None:
        tracer = RecordingTracer()
        llm = FakeLLM(
            cross_groups=[["C1", "C9"]], cross_contradictions=[(["C2", "C3"], "They disagree.")]
        )
        traced_run(factory, llm, two_sources(), tracer)
        root = tracer.root
        assert root is not None
        node = root.child("cross-check-claims")
        assert node.input == {
            "claim_ids": [f"C{n}" for n in range(1, 17)],
            "source_ids": ["S1", "S2"],
        }
        assert node.output == {
            "source_groups": 0,
            "claim_groups": 1,
            "merged_claims": 15,
            "corroborated": 1,
            "contradictions": 1,
        }
        assert node.closed and node.error is None
        synth = root.child("synthesize-brief")
        assert synth.input == {
            "topic": TOPIC,
            "topic_type": "evergreen",
            "merged_claim_ids": [
                "C1",
                *[f"C{n}" for n in range(2, 9)],
                *[f"C{n}" for n in range(10, 17)],
            ],
        }

    def test_cross_check_failure_marks_its_observation_and_the_root(
        self, factory: SessionFactory
    ) -> None:
        tracer = RecordingTracer()
        llm = FakeLLM(cross_error=LLMCallError("cross_check", "schema", "bad", None))
        traced_run(factory, llm, two_sources(), tracer)
        root = tracer.root
        assert root is not None
        assert root.child("cross-check-claims").error == "LLMCallError"
        assert root.error == "openrouter:cross_check: schema (no status)"

    def test_each_fact_gets_a_step_with_its_quotes(self, factory: SessionFactory) -> None:
        tracer = RecordingTracer()
        traced_run(factory, FakeLLM(), two_sources(), tracer)
        root = tracer.root
        assert root is not None
        fact = root.child("fact C1")
        assert fact.input == {"topic": TOPIC, "claim_id": "C1"}
        assert isinstance(fact.output, dict)
        assert fact.output["fact"] == "A fact."
        assert fact.output["quotes"] == [
            {"source": "S1: a.com, T https://a.com/1", "url": "https://a.com/1", "quote": QUOTE}
        ]

    def test_run_records_its_duration_and_cost(self, factory: SessionFactory) -> None:
        tracer = RecordingTracer()
        traced_run(factory, FakeLLM(), two_sources(), tracer)
        root = tracer.root
        assert root is not None
        cost = root.metadata["cost_usd"]
        assert isinstance(cost, dict)
        assert set(cost) == {"llm", "exa", "jev", "total"}
        assert isinstance(root.metadata["duration_seconds"], float)

    def test_tags_come_from_the_origin_and_the_planned_topic_type(
        self, factory: SessionFactory
    ) -> None:
        tracer = RecordingTracer()
        traced_run(factory, FakeLLM(topic_type="current"), two_sources(), tracer, "experiment")
        assert tracer.tags == ["origin:experiment", "topic_type:current"]
        opened = [e for e in tracer.events if e[0] in ("open", "topic_type")]
        assert opened.index(("topic_type", "current")) == opened.index(("open", "quick-scan")) - 1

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
        search = FakeSearch([hit("https://a.com/1", 1, text=None)], scan_hits=[hit("https://s", 1)])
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
        corroborated = Score(
            "Corroborated claims", 0.0, "NUMERIC", "0 of 16 merged claims", {},
            f"{'c' * 32}-corroborated",
        )  # fmt: skip
        contradictions = Score(
            "Contradictions", 0.0, "NUMERIC", None, {}, f"{'c' * 32}-contradictions"
        )
        reflection = [
            Score("Reflection rounds", 1.0, "NUMERIC", None, {}, f"{'c' * 32}-reflection-rounds"),
            Score(
                "Selected draft", 1.0, "NUMERIC", "draft 1 of 1", {}, f"{'c' * 32}-selected-draft"
            ),
            Score("Reflector problems", 0.0, "NUMERIC", None, {}, f"{'c' * 32}-reflector-problems"),
        ]
        assert scores == [m1, corroborated, contradictions, *reflection]
        assert "Quote check" not in [s.name for s in scores]  # quotes are the M2 eval's job

    def test_cross_check_scores_count_corroborated_claims_and_contradictions(
        self, factory: SessionFactory
    ) -> None:
        tracer = RecordingTracer(trace_id="c" * 32)
        llm = FakeLLM(
            cross_groups=[["C1", "C9"], ["C2", "C10"]],
            cross_contradictions=[(["C3", "C4"], "They disagree.")],
        )
        traced_run(factory, llm, two_sources(), tracer)
        [(_, scores)] = tracer.sent
        assert scores[-5:-3] == [
            Score(
                "Corroborated claims", 2.0, "NUMERIC", "2 of 14 merged claims", {},
                f"{'c' * 32}-corroborated",
            ),
            Score("Contradictions", 1.0, "NUMERIC", None, {}, f"{'c' * 32}-contradictions"),
        ]  # fmt: skip

    def test_insufficient_after_cross_check_reports_cross_check_scores(
        self, factory: SessionFactory
    ) -> None:
        brief_id = new_brief(factory)
        seen: list[str] = []
        tracer = RecordingTracer(on_scores=lambda: seen.append(load(factory, brief_id).status))
        llm = FakeLLM(claims_per_source=4, cross_groups=[["C1", "C5"]])
        run_pipeline(brief_id, TOPIC, deps_for(factory, llm, two_sources(), tracer))
        assert seen == ["insufficient"]
        [(_, scores)] = tracer.sent
        assert [(s.name, s.value) for s in scores] == [
            ("Corroborated claims", 1.0),
            ("Contradictions", 0.0),
        ]

    def test_failed_checks_carry_their_reason(self, factory: SessionFactory) -> None:
        llm = FakeLLM(summary_claim_ids=["C99"])
        tracer = RecordingTracer()
        traced_run(factory, llm, FakeSearch([hit("https://a.com/1", 1)]), tracer)
        [(_, scores)] = tracer.sent
        [m1] = [s for s in scores if s.name == "Format check"]
        assert (m1.value, m1.comment) == (0.0, "summary cites C99, which does not exist")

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

    def send_step_scores(self, trace_id: str, scores: Sequence[StepScore]) -> None:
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


# --- reflection: the loop, the selection, graceful degradation ------------------------------

DRAFT_IDS = {
    0: [f"C{n}" for n in range(1, 9)],
    1: [*[f"C{n}" for n in range(1, 8)], "C9"],
    2: [*[f"C{n}" for n in range(1, 8)], "C10"],
}


def reflecting(
    script: list[list[str]],
    reflect_errors: dict[int, Exception] | None = None,
    synth_errors_by_call: dict[int, Exception] | None = None,
    summary_ids_by_call: dict[int, list[str]] | None = None,
    synth_ids_by_call: dict[int, list[str]] | None = None,
) -> FakeLLM:
    """A FakeLLM whose drafts differ in their last claim; the reflector follows the script."""
    return FakeLLM(
        reflect_script=script,
        reflect_errors=reflect_errors or {},
        synth_ids_by_call=synth_ids_by_call or DRAFT_IDS,
        synth_errors_by_call=synth_errors_by_call or {},
        summary_ids_by_call=summary_ids_by_call or {},
    )


def saved_ids(factory: SessionFactory, brief_id: str) -> list[str]:
    brief = load(factory, brief_id).brief
    assert brief is not None
    return [c.id for c in brief.claims]


def run_two_sources(factory: SessionFactory, llm: FakeLLM) -> tuple[str, RecordingTracer]:
    tracer = RecordingTracer(trace_id="c" * 32)
    return traced_run(factory, llm, two_sources(), tracer), tracer


class TestReflectionLoop:
    # Live finding 2026-11-24: revision 2 re-added C16, C27 and C31 that the reviewer had
    # rejected in round 1, and the saved draft contained them. Rejected claims must stay out.
    def test_a_claim_rejected_for_m3_or_m4_is_not_offered_to_later_revisions(
        self, factory: SessionFactory
    ) -> None:
        llm = reflecting([["M2:C8"], ["M3:C9"], []])
        run_two_sources(factory, llm)
        assert '<claim id="C8"' in llm.synth_users[0]
        assert '<claim id="C8"' not in llm.synth_users[1]
        assert '<claim id="C8"' not in llm.synth_users[2]
        assert '<claim id="C9"' not in llm.synth_users[2]

    def test_m5_and_m7_problems_do_not_remove_claims(self, factory: SessionFactory) -> None:
        llm = reflecting([["M4:C8", "M5:C8"], []])
        run_two_sources(factory, llm)
        assert '<claim id="C8"' in llm.synth_users[1]

    def test_no_revision_when_rejections_leave_fewer_than_eight_claims(
        self, factory: SessionFactory
    ) -> None:
        many = [f"M2:C{n}" for n in range(1, 20)]
        llm = reflecting([many, []])
        brief_id, _ = run_two_sources(factory, llm)
        assert len(llm.synth_users) == 1  # the loop stops; draft 1 is kept
        assert load(factory, brief_id).status == "complete"

    # Scenario review: the fewest-problems rule used to restore a draft with a claim the
    # reviewer had rejected (false or drifted) just because it had fewer other problems.
    def test_a_draft_with_a_rejected_claim_loses_to_one_without_it(
        self, factory: SessionFactory
    ) -> None:
        llm = reflecting(
            [["M3:C8", "M4", "M4"], ["M4"] * 4, ["M4"] * 5],
            synth_ids_by_call={0: DRAFT_IDS[0], 1: DRAFT_IDS[1], 2: DRAFT_IDS[2]},
        )
        brief_id, tracer = run_two_sources(factory, llm)
        assert saved_ids(factory, brief_id) == DRAFT_IDS[1]
        assert tracer.root is not None
        assert run_metadata(tracer) == {"draft_problem_counts": [3, 4, 5], "selected_draft": 2}

    def test_a_rejected_claim_in_every_draft_falls_back_to_the_usual_rules(
        self, factory: SessionFactory
    ) -> None:
        llm = reflecting(
            [["M2:C1", "M4", "M4"], ["M4"], ["M4"] * 2],
            synth_ids_by_call={0: DRAFT_IDS[0], 1: DRAFT_IDS[0], 2: DRAFT_IDS[0]},
        )
        brief_id, _ = run_two_sources(factory, llm)
        assert saved_ids(factory, brief_id) == DRAFT_IDS[0]

    # An M1-clean draft whose review failed beats an M1-broken reviewed draft.
    def test_an_unreviewed_m1_clean_draft_beats_a_reviewed_m1_broken_one(
        self, factory: SessionFactory
    ) -> None:
        error = LLMCallError("reflect", "timeout", "slow", None)
        llm = reflecting([["M4"]], reflect_errors={1: error}, summary_ids_by_call={0: ["C99"]})
        brief_id, tracer = run_two_sources(factory, llm)
        assert saved_ids(factory, brief_id) == DRAFT_IDS[1]
        assert tracer.root is not None
        assert run_metadata(tracer) == {"draft_problem_counts": [2, None], "selected_draft": 2}
        [(_, scores)] = tracer.sent
        assert "Reflector problems" not in [score.name for score in scores]
        assert "Selected draft" in [score.name for score in scores]

    def test_a_clean_first_draft_is_reflected_once_and_saved(self, factory: SessionFactory) -> None:
        llm = reflecting([[]])
        brief_id, _ = run_two_sources(factory, llm)
        assert (len(llm.synth_users), len(llm.reflect_users)) == (1, 1)
        assert saved_ids(factory, brief_id) == DRAFT_IDS[0]

    def test_a_problem_draft_is_revised_and_a_clean_revision_stops_the_loop(
        self, factory: SessionFactory
    ) -> None:
        llm = reflecting([["M4", "M2"], []])
        brief_id, _ = run_two_sources(factory, llm)
        assert (len(llm.synth_users), len(llm.reflect_users)) == (2, 2)
        assert saved_ids(factory, brief_id) == DRAFT_IDS[1]

    def test_at_most_two_revisions_and_three_reflect_calls(self, factory: SessionFactory) -> None:
        llm = reflecting([["M4"], ["M4"], ["M4"], ["M4"]])
        run_two_sources(factory, llm)
        assert (len(llm.synth_users), len(llm.reflect_users)) == (3, 3)

    def test_the_revision_is_given_the_previous_draft_and_every_problem(
        self, factory: SessionFactory
    ) -> None:
        llm = reflecting([["M4", "M5"], []])
        run_two_sources(factory, llm)
        revise_user = llm.synth_users[1]
        assert "<previous_draft>" in revise_user and "<problems>" in revise_user
        assert "problem 1" in revise_user and "fix 2" in revise_user
        assert "M4" in revise_user and "M5" in revise_user
        assert "<previous_draft>" not in llm.synth_users[0]

    def test_code_problems_are_fed_to_the_revision_too(self, factory: SessionFactory) -> None:
        llm = reflecting([[], []], summary_ids_by_call={0: ["C99"]})
        run_two_sources(factory, llm)
        # draft 1 is clean for the reflector but has an M1 problem, so it is still revised
        assert len(llm.synth_users) == 2
        assert "summary cites C99, which does not exist" in llm.synth_users[1]

    def test_the_fewest_problems_wins(self, factory: SessionFactory) -> None:
        llm = reflecting([["M4"] * 3, ["M4"], ["M4"] * 2])
        brief_id, _ = run_two_sources(factory, llm)
        assert saved_ids(factory, brief_id) == DRAFT_IDS[1]

    def test_ties_go_to_the_later_draft(self, factory: SessionFactory) -> None:
        llm = reflecting([["M4"], ["M4"], ["M4"]])
        brief_id, _ = run_two_sources(factory, llm)
        assert saved_ids(factory, brief_id) == DRAFT_IDS[2]

    def test_a_draft_with_an_m1_problem_is_set_aside_even_with_fewer_problems(
        self, factory: SessionFactory
    ) -> None:
        llm = reflecting([["M4"] * 5, [], ["M4"] * 6], summary_ids_by_call={1: ["C99"]})
        brief_id, _ = run_two_sources(factory, llm)
        record = load(factory, brief_id)
        assert saved_ids(factory, brief_id) == DRAFT_IDS[0]  # draft 3 has 6, draft 1 has 5
        assert (record.status, record.passed) == ("complete", True)

    def test_when_every_draft_has_an_m1_problem_the_fewest_is_saved_and_fails(
        self, factory: SessionFactory
    ) -> None:
        llm = reflecting(
            [["M4"] * 3, ["M4"], ["M4"] * 2],
            summary_ids_by_call={0: ["C99"], 1: ["C99"], 2: ["C99"]},
        )
        brief_id, _ = run_two_sources(factory, llm)
        record = load(factory, brief_id)
        assert saved_ids(factory, brief_id) == DRAFT_IDS[1]
        assert (record.status, record.passed) == ("complete", False)

    def test_reflector_problems_are_not_stored_as_verdicts(self, factory: SessionFactory) -> None:
        llm = reflecting([["M2", "M3", "M4", "M5"], []])
        brief_id, _ = run_two_sources(factory, llm)
        record = load(factory, brief_id)
        assert [(v.criterion, v.source) for v in record.verdicts if v.source == "code"] == [
            ("M1", "code")
        ]
        assert record.rulebook_version == RULEBOOK_VERSION == 3
        assert all(v.rulebook_version == 3 for v in record.verdicts)

    def test_a_reflect_failure_on_the_first_draft_keeps_it_and_the_run_completes(
        self, factory: SessionFactory
    ) -> None:
        error = LLMCallError("reflect", "schema", "bad", None)
        llm = reflecting([], reflect_errors={0: error})
        brief_id, tracer = run_two_sources(factory, llm)
        record = load(factory, brief_id)
        assert (record.status, record.passed) == ("complete", True)
        assert len(llm.synth_users) == 1
        assert saved_ids(factory, brief_id) == DRAFT_IDS[0]
        assert tracer.root is not None
        assert tracer.root.child("reflect-draft").error == "openrouter:reflect: schema (no status)"

    def test_a_revise_failure_keeps_the_best_draft_so_far(self, factory: SessionFactory) -> None:
        error = LLMCallError("synthesize", "timeout", "slow", None)
        llm = reflecting([["M4", "M4"], [], []], synth_errors_by_call={1: error})
        brief_id, tracer = run_two_sources(factory, llm)
        assert load(factory, brief_id).status == "complete"
        assert saved_ids(factory, brief_id) == DRAFT_IDS[0]
        assert len(llm.reflect_users) == 1
        assert tracer.root is not None
        assert tracer.root.child("revise-draft").error is not None

    def test_a_synthesis_error_in_a_revision_keeps_the_best_draft(
        self, factory: SessionFactory
    ) -> None:
        # the revision keeps only 2 resolvable claims, so no brief can be built from it
        llm = reflecting([["M4"], []], synth_ids_by_call={1: ["C98", "C99", *DRAFT_IDS[0][:7]]})
        brief_id, _ = run_two_sources(factory, llm)
        assert load(factory, brief_id).status == "complete"
        assert saved_ids(factory, brief_id) == DRAFT_IDS[0]

    def test_a_reflect_failure_on_a_revision_drops_that_draft_and_keeps_the_earlier_one(
        self, factory: SessionFactory
    ) -> None:
        error = LLMCallError("reflect", "timeout", "slow", None)
        llm = reflecting([["M4"] * 4], reflect_errors={1: error})
        brief_id, _ = run_two_sources(factory, llm)
        assert (len(llm.synth_users), len(llm.reflect_users)) == (2, 2)
        assert saved_ids(factory, brief_id) == DRAFT_IDS[0]

    def test_a_failing_first_synthesis_still_ends_the_run_in_error(
        self, factory: SessionFactory
    ) -> None:
        error = LLMCallError("synthesize", "schema", "bad", None)
        llm = reflecting([], synth_errors_by_call={0: error})
        brief_id, _ = run_two_sources(factory, llm)
        assert load(factory, brief_id).status == "error"
        assert llm.reflect_users == []


class TestReflectionTrace:
    def test_each_round_has_reflect_and_revise_stages(self, factory: SessionFactory) -> None:
        _, tracer = run_two_sources(factory, reflecting([["M4"], []]))
        assert tracer.root is not None
        names = [(c.name, c.kind) for c in tracer.root.children if not c.name.startswith("fact ")]
        assert names[9:] == [
            ("synthesize-brief", "chain"),
            ("reflect-draft", "chain"),
            ("revise-draft", "chain"),
            ("reflect-draft", "chain"),
            ("validate-brief", "guardrail"),
            ("judge-facts", "guardrail"),
        ]
        assert all(node.closed and node.error is None for node in tracer.root.walk())

    def test_reflect_draft_reports_the_draft_and_problem_counts_by_criterion(
        self, factory: SessionFactory
    ) -> None:
        _, tracer = run_two_sources(factory, reflecting([["M2", "M4", "M4"], []]))
        assert tracer.root is not None
        first, second = [c for c in tracer.root.children if c.name == "reflect-draft"]
        assert first.input == {"draft": 1} and second.input == {"draft": 2}
        assert first.output == {"M2": 1, "M3": 0, "M4": 2, "M5": 0, "M1": 0, "total": 3}
        assert second.output == {"M2": 0, "M3": 0, "M4": 0, "M5": 0, "M1": 0, "total": 0}
        listed = strings_in(first.metadata["problems"])
        assert {"problem 1", "problem 2", "problem 3"} <= set(listed)

    def test_reflect_and_revise_stages_name_the_prompt_version_they_used(
        self, factory: SessionFactory
    ) -> None:
        _, tracer = run_two_sources(factory, reflecting([["M4"], []]))
        assert tracer.root is not None
        for node in tracer.root.children:
            if node.name == "reflect-draft":
                assert node.metadata["prompt"] == "simone/reflect"
                assert node.metadata["prompt_version"] == 3
            if node.name == "revise-draft":
                assert node.metadata["prompt"] == "simone/revise"
                assert node.metadata["prompt_version"] == 5

    def test_extract_and_cross_check_stages_name_the_prompt_version_they_used(
        self, factory: SessionFactory
    ) -> None:
        _, tracer = run_two_sources(factory, reflecting([[]]))
        assert tracer.root is not None
        extracts = [c for c in tracer.root.children if c.name == "extract-claims"]
        assert len(extracts) == 2
        for node in extracts:
            assert (node.metadata["prompt"], node.metadata["prompt_version"]) == (
                "simone/extract_for_question",
                7,
            )
        node = tracer.root.child("cross-check-claims")
        assert (node.metadata["prompt"], node.metadata["prompt_version"]) == (
            "simone/cross_check",
            9,
        )

    def test_a_failed_reflect_still_names_its_prompt(self, factory: SessionFactory) -> None:
        error = LLMCallError("reflect", "timeout", "slow", None)
        _, tracer = run_two_sources(factory, reflecting([], reflect_errors={0: error}))
        assert tracer.root is not None
        node = tracer.root.child("reflect-draft")
        assert node.error is not None
        assert (node.metadata["prompt"], node.metadata["prompt_version"]) == ("simone/reflect", 3)

    def test_revise_draft_reports_the_claims_added_and_removed(
        self, factory: SessionFactory
    ) -> None:
        _, tracer = run_two_sources(factory, reflecting([["M4"], []]))
        assert tracer.root is not None
        revise = tracer.root.child("revise-draft")
        assert revise.input == {"draft": 2}
        assert revise.output == {"added_claim_ids": ["C9"], "removed_claim_ids": ["C8"]}

    def test_run_metadata_has_the_problem_counts_and_the_selected_draft(
        self, factory: SessionFactory
    ) -> None:
        _, tracer = run_two_sources(factory, reflecting([["M4"] * 3, ["M4"], ["M4"] * 2]))
        assert tracer.root is not None
        assert run_metadata(tracer) == {"draft_problem_counts": [3, 1, 2], "selected_draft": 2}

    def test_a_failed_reflect_has_no_count_in_the_metadata(self, factory: SessionFactory) -> None:
        error = LLMCallError("reflect", "timeout", "slow", None)
        _, tracer = run_two_sources(factory, reflecting([["M4"] * 2], reflect_errors={1: error}))
        assert tracer.root is not None
        assert run_metadata(tracer) == {"draft_problem_counts": [2, None], "selected_draft": 1}

    def test_reflection_scores_follow_the_commit(self, factory: SessionFactory) -> None:
        brief_id = new_brief(factory)
        seen: list[str] = []
        tracer = RecordingTracer(
            trace_id="c" * 32, on_scores=lambda: seen.append(load(factory, brief_id).status)
        )
        llm = reflecting([["M4"] * 3, ["M4"], ["M4"] * 2])
        run_pipeline(brief_id, TOPIC, deps_for(factory, llm, two_sources(), tracer))
        assert seen == ["complete"]
        [(_, scores)] = tracer.sent
        assert scores[-3:] == [
            Score("Reflection rounds", 3.0, "NUMERIC", None, {}, f"{'c' * 32}-reflection-rounds"),
            Score(
                "Selected draft", 2.0, "NUMERIC", "draft 2 of 3", {}, f"{'c' * 32}-selected-draft"
            ),
            Score("Reflector problems", 1.0, "NUMERIC", None, {}, f"{'c' * 32}-reflector-problems"),
        ]


def test_widened_quotes_reach_the_saved_brief_and_pass_validation(
    factory: SessionFactory,
) -> None:
    tracer = RecordingTracer()
    sentence = f"In lab tests, {QUOTE} and more."
    brief_id = traced_run(factory, FakeLLM(), two_sources(f"Intro. {sentence} Outro."), tracer)
    record = load(factory, brief_id)
    assert (record.status, record.passed) == ("complete", True)
    assert record.brief is not None
    assert {q.text for c in record.brief.claims for q in c.quotes} == {sentence}
    root = tracer.root
    assert root is not None
    widen = root.child("widen-quotes")
    assert isinstance(widen.output, dict)
    assert widen.output["widened"] == [f"C{n}" for n in range(1, 17)]


# --- the board step saved on the brief --------------------------------------------------------


def stored_step(factory: SessionFactory, brief_id: str) -> str | None:
    with factory() as db:
        value: str | None = db.execute(
            sa.text("SELECT current_step FROM briefs WHERE id = :id"), {"id": brief_id}
        ).scalar_one()
    return value


class ProbeRunSpan(RecordingRunSpan):
    """Reads the brief's saved step, from its own session, as each stage opens."""

    def __init__(self, node: Node, tracer: "StepProbe", trace_id: str | None) -> None:
        super().__init__(node, tracer, trace_id)
        self._probe = tracer

    def stage(
        self,
        name: str,
        kind: StageKind,
        *,
        input: JsonValue,
        metadata: Mapping[str, JsonValue] | None = None,
    ) -> AbstractContextManager[RecordingSpan]:
        self._probe.seen.append((name, stored_step(self._probe.factory, self._probe.brief_id)))
        return super().stage(name, kind, input=input, metadata=metadata)


class StepProbe(RecordingTracer):
    def __init__(self, factory: SessionFactory) -> None:
        super().__init__()
        self.factory = factory
        self.brief_id = ""
        self.seen: list[tuple[str, str | None]] = []

    @contextmanager
    def run(self, *, topic: str, origin: Origin | None, brief_id: str) -> Iterator[ProbeRunSpan]:
        del origin
        self.brief_id = brief_id
        self.root = Node("simone-research-brief", "chain", {"topic": topic})
        yield ProbeRunSpan(self.root, self, self.trace_id)

    def steps(self) -> list[str | None]:
        """The saved step at each board stage's opening, repeats collapsed."""
        shown = [step for name, step in self.seen if not name.startswith("fact ")]
        return [s for i, s in enumerate(shown) if i == 0 or shown[i - 1] != s]


ALL_KEYS = [step.key for step in BOARD_STEPS]


def probed_run(
    factory: SessionFactory,
    llm: FakeLLM,
    search: FakeSearch,
    *,
    origin: Origin = "api",
    gate: FakeGate | None = None,
) -> tuple[str, StepProbe]:
    brief_id = new_brief(factory, origin)
    probe = StepProbe(factory)
    run_pipeline(brief_id, TOPIC, deps_for(factory, llm, search, probe, gate=gate))
    return brief_id, probe


def test_each_stage_opens_with_its_board_step_already_saved(factory: SessionFactory) -> None:
    brief_id, probe = probed_run(factory, FakeLLM(), two_sources())
    assert load(factory, brief_id).status == "complete"
    for name, step in probe.seen:
        board = step_for_stage(name)
        if board is not None:
            assert step == board.key, name


def test_a_judged_run_goes_through_the_eight_steps_in_order_and_clears_the_step(
    factory: SessionFactory,
) -> None:
    brief_id, probe = probed_run(factory, FakeLLM(), two_sources())
    record = load(factory, brief_id)
    assert (record.status, record.passed, record.judged_with is not None) == (
        "complete", True, True,
    )  # fmt: skip
    assert probe.steps() == ALL_KEYS
    assert stored_step(factory, brief_id) is None


def test_the_review_loop_stays_on_one_step(factory: SessionFactory) -> None:
    brief_id, probe = probed_run(
        factory, reflecting([["M4"] * 3, ["M4"], ["M4"] * 2]), two_sources()
    )
    names = [name for name, _ in probe.seen]
    assert names.count("reflect-draft") == 3
    assert "revise-draft" in names
    assert probe.steps() == ALL_KEYS
    assert stored_step(factory, brief_id) is None


def test_a_brief_failing_the_format_check_stops_at_step_seven(factory: SessionFactory) -> None:
    brief_id, probe = probed_run(factory, FakeLLM(summary_claim_ids=["C99"]), two_sources())
    assert (load(factory, brief_id).status, load(factory, brief_id).passed) == ("complete", False)
    assert probe.steps() == ALL_KEYS[:7]
    assert stored_step(factory, brief_id) is None


def test_an_experiment_run_saves_its_steps_too(factory: SessionFactory) -> None:
    brief_id, probe = probed_run(factory, FakeLLM(), two_sources(), origin="experiment")
    assert load(factory, brief_id).status == "complete"
    assert probe.steps() == ALL_KEYS[:7]
    assert stored_step(factory, brief_id) is None


def test_an_insufficient_run_clears_the_step(factory: SessionFactory) -> None:
    brief_id, probe = probed_run(
        factory, FakeLLM(), FakeSearch([], scan_hits=[hit("https://s", 1)])
    )
    assert load(factory, brief_id).status == "insufficient"
    assert probe.steps() == ALL_KEYS[:2]
    assert stored_step(factory, brief_id) is None


def test_an_error_run_clears_the_step(factory: SessionFactory) -> None:
    llm = FakeLLM(cross_error=LLMCallError("cross_check", "http", "boom", 500))
    brief_id, probe = probed_run(factory, llm, two_sources())
    assert load(factory, brief_id).status == "error"
    assert probe.steps() == ALL_KEYS[:4]
    assert stored_step(factory, brief_id) is None


def test_every_stage_the_run_opens_is_a_board_step(factory: SessionFactory) -> None:
    tracer = RecordingTracer()
    llm = reflecting([["M4"] * 3, ["M4"], ["M4"] * 2])
    traced_run(factory, llm, two_sources(), tracer)
    assert tracer.root is not None
    names = {n.name for n in tracer.root.walk() if n is not tracer.root}
    assert "judge-facts" in names
    unmapped = {n for n in names if not n.startswith("fact ") and step_for_stage(n) is None}
    assert unmapped == set()


def test_a_step_that_cannot_be_saved_never_stops_the_run(
    factory: SessionFactory, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*args: object, **kwargs: object) -> bool:
        raise OperationalError("UPDATE", {}, Exception("down"))

    monkeypatch.setattr("agents.research.pipeline.run.set_current_step", broken)
    brief_id, _ = probed_run(factory, FakeLLM(), two_sources())
    record = load(factory, brief_id)
    assert (record.status, record.passed) == ("complete", True)
    assert "could not save step planning" in caplog.text


# --- angle first: the question each brief answers ----------------------------------------------

OWNER_TOPIC = "why do cats purr?"


def stored_angle(factory: SessionFactory, brief_id: str) -> tuple[object, ...]:
    with factory() as db:
        row = db.execute(
            sa.text(
                "SELECT angle_question, angle_source, angle_attempt FROM briefs WHERE id = :id"
            ),
            {"id": brief_id},
        ).one()
    return tuple(row)


def run_topic(
    factory: SessionFactory,
    topic: str,
    llm: FakeLLM,
    search: FakeSearch,
    tracer: Tracer | None = None,
    origin: Origin = "api",
) -> str:
    with factory() as db:
        brief_id = create_running_brief(db, topic=topic, origin=origin, forced=False)
    run_pipeline(brief_id, topic, deps_for(factory, llm, search, tracer))
    return brief_id


class TestOwnersQuestion:
    def test_a_topic_ending_in_a_question_mark_is_answered_word_for_word(
        self, factory: SessionFactory
    ) -> None:
        # The plan model reads it as no question; the "?" shortcut wins, in code.
        llm = FakeLLM(is_question=False)
        search = two_sources()
        brief_id = run_topic(factory, OWNER_TOPIC, llm, search)
        record = load(factory, brief_id)
        assert (record.status, record.passed, record.schema_version) == ("complete", True, 4)
        assert stored_angle(factory, brief_id) == (OWNER_TOPIC, "owner", 1)
        assert record.brief is not None
        assert (record.brief.angle_question, record.brief.angle_source) == (OWNER_TOPIC, "owner")
        assert record.brief.answer is not None and record.brief.angle is None
        assert llm.choose_users == []  # no scan, no angle choice
        assert search.asked == QUERIES

    def test_the_owners_question_is_saved_before_any_model_call(
        self, factory: SessionFactory
    ) -> None:
        seen: list[tuple[object, ...]] = []
        with factory() as db:
            brief_id = create_running_brief(db, topic=OWNER_TOPIC, origin="api", forced=False)
        llm = FakeLLM(on_plan=lambda: seen.append(stored_angle(factory, brief_id)))
        run_pipeline(brief_id, OWNER_TOPIC, deps_for(factory, llm, two_sources()))
        assert seen == [(OWNER_TOPIC, "owner", 1)]

    def test_a_topic_the_plan_model_reads_as_a_question_is_the_owners(
        self, factory: SessionFactory
    ) -> None:
        llm = FakeLLM(is_question=True)
        search = two_sources()
        brief_id = run_topic(factory, TOPIC, llm, search)
        assert stored_angle(factory, brief_id) == (TOPIC, "owner", 1)
        assert llm.choose_users == []
        assert search.asked == QUERIES
        brief = load(factory, brief_id).brief
        assert brief is not None and brief.angle_question == TOPIC

    def test_the_question_reaches_target_queries_extract_and_synthesize(
        self, factory: SessionFactory
    ) -> None:
        llm = FakeLLM()
        run_topic(factory, OWNER_TOPIC, llm, two_sources())
        question = f"<question>{OWNER_TOPIC}</question>"
        [target_user] = llm.target_users
        assert question in target_user and f"<topic>{OWNER_TOPIC}</topic>" in target_user
        assert "<today>2026-11-24</today>" in target_user
        assert llm.extract_users and all(question in user for user in llm.extract_users)
        [synth_user] = llm.synth_users
        assert question in synth_user


class TestSimonesAngle:
    def test_simone_picks_a_question_from_the_quick_scan_and_researches_it(
        self, factory: SessionFactory
    ) -> None:
        llm = FakeLLM()
        search = FakeSearch(
            [hit("https://a.com/1", 1), hit("https://b.com/1", 2)],
            scan_hits=[hit("https://scan.com/1", 1, text="Scan page body.")],
        )
        brief_id = run_topic(factory, TOPIC, llm, search)
        record = load(factory, brief_id)
        assert (record.status, record.passed) == ("complete", True)
        assert search.asked == SCAN_QUERIES + QUERIES
        [choose_user] = llm.choose_users
        assert f"<topic>{TOPIC}</topic>" in choose_user
        assert "<today>2026-11-24</today>" in choose_user
        assert "Scan page body." in choose_user and 'title="T https://scan.com/1"' in choose_user
        assert stored_angle(factory, brief_id) == (ANGLE_QUESTION, "simone", 1)
        assert record.brief is not None
        assert (record.brief.angle_question, record.brief.angle_source) == (
            ANGLE_QUESTION, "simone",
        )  # fmt: skip
        assert all(f"<question>{ANGLE_QUESTION}</question>" in u for u in llm.extract_users)

    def test_the_scan_pages_are_used_only_to_choose_the_angle(
        self, factory: SessionFactory
    ) -> None:
        llm = FakeLLM()
        search = FakeSearch(
            [hit("https://a.com/1", 1), hit("https://b.com/1", 2)],
            scan_hits=[hit("https://scan.com/1", 1, text="Scan page body.")],
        )
        brief_id = run_topic(factory, TOPIC, llm, search)
        with factory() as db:
            pages = get_source_pages(db, brief_id)
        assert sorted(p.url for p in pages.values()) == ["https://a.com/1", "https://b.com/1"]
        assert not any("Scan page body." in user for user in llm.extract_users)
        brief = load(factory, brief_id).brief
        assert brief is not None
        assert "https://scan.com/1" not in [s.url for s in brief.sources]

    def test_the_angle_is_saved_before_the_targeted_research_starts(
        self, factory: SessionFactory
    ) -> None:
        seen: list[tuple[object, ...]] = []
        with factory() as db:
            brief_id = create_running_brief(db, topic=TOPIC, origin="api", forced=False)
        llm = FakeLLM(on_target_queries=lambda: seen.append(stored_angle(factory, brief_id)))
        run_pipeline(brief_id, TOPIC, deps_for(factory, llm, two_sources()))
        assert seen == [(ANGLE_QUESTION, "simone", 1)]

    def test_a_scan_with_no_usable_pages_ends_insufficient_with_no_angle(
        self, factory: SessionFactory
    ) -> None:
        llm = FakeLLM()
        search = FakeSearch([hit("https://a.com/1", 1)], scan_hits=[hit("https://s.com", 1, None)])
        brief_id = run_topic(factory, TOPIC, llm, search)
        record = load(factory, brief_id)
        assert (record.status, record.error_detail) == (
            "insufficient", "quick scan: no usable sources",
        )  # fmt: skip
        assert stored_angle(factory, brief_id) == (None, None, None)
        assert llm.choose_users == [] and llm.target_users == []
        assert search.asked == SCAN_QUERIES

    def test_targeted_research_with_no_usable_sources_keeps_its_wording(
        self, factory: SessionFactory
    ) -> None:
        search = FakeSearch([hit("https://a.com/1", 1, None)], scan_hits=[hit("https://s.com", 1)])
        brief_id = run_topic(factory, TOPIC, FakeLLM(), search)
        record = load(factory, brief_id)
        assert (record.status, record.error_detail) == ("insufficient", "no usable sources")
        # Both of Simone's angles found nothing usable; the card names the second.
        assert stored_angle(factory, brief_id) == (SECOND_ANGLE_QUESTION, "simone", 2)
        assert stored_first_angle(factory, brief_id) == (ANGLE_QUESTION, "No usable sources found")

    def test_an_experiment_brief_with_a_question_is_schema_3(self, factory: SessionFactory) -> None:
        brief_id = run_topic(factory, TOPIC, FakeLLM(), two_sources(), origin="experiment")
        record = load(factory, brief_id)
        assert (record.status, record.schema_version) == ("complete", 3)


class TestAngleTrace:
    def test_the_angle_stages_run_in_step_one_and_name_their_prompts(
        self, factory: SessionFactory
    ) -> None:
        tracer = RecordingTracer()
        search = FakeSearch(
            [hit("https://a.com/1", 1), hit("https://b.com/1", 2)],
            scan_hits=[hit("https://scan.com/1", 1)],
        )
        run_topic(factory, TOPIC, FakeLLM(), search, tracer)
        root = tracer.root
        assert root is not None
        names = [c.name for c in root.children]
        assert names[:5] == [
            "plan-topic", "quick-scan", "choose-angle", "target-queries", "search-sources",
        ]  # fmt: skip
        for name in ("quick-scan", "choose-angle", "target-queries"):
            step = step_for_stage(name)
            assert step is not None and step.number == 1
        plan = root.child("plan-topic")
        assert plan.output == {
            "topic_type": "evergreen", "confidence": "high", "is_question": False,
            "scan_queries": SCAN_QUERIES,
        }  # fmt: skip
        scan = root.child("quick-scan")
        assert scan.input == {"queries": SCAN_QUERIES}
        assert isinstance(scan.output, dict)
        assert scan.output["sources"] == [
            {"id": "S1", "url": "https://scan.com/1", "title": "T https://scan.com/1",
             "publisher": "scan.com"},
        ]  # fmt: skip
        choose = root.child("choose-angle")
        assert choose.output == {"question": ANGLE_QUESTION}
        assert (choose.metadata["prompt"], choose.metadata["prompt_version"]) == (
            "simone/choose_angle", 11,
        )  # fmt: skip
        target = root.child("target-queries")
        assert target.input == {"question": ANGLE_QUESTION, "today": "2026-11-24"}
        assert target.output == {"queries": QUERIES}
        assert (target.metadata["prompt"], target.metadata["prompt_version"]) == (
            "simone/target_queries", 13,
        )  # fmt: skip
        assert root.metadata["angle"] == {
            "question": ANGLE_QUESTION,
            "source": "simone",
            "is_question": False,
            "question_mark_shortcut": False,
            "scan_sources": ["https://scan.com/1"],
        }

    def test_the_owners_question_is_recorded_with_the_shortcut(
        self, factory: SessionFactory
    ) -> None:
        tracer = RecordingTracer()
        run_topic(factory, OWNER_TOPIC, FakeLLM(), two_sources(), tracer)
        root = tracer.root
        assert root is not None
        assert "quick-scan" not in [c.name for c in root.children]
        assert root.metadata["angle"] == {
            "question": OWNER_TOPIC,
            "source": "owner",
            "is_question": False,
            "question_mark_shortcut": True,
            "scan_sources": [],
        }


# --- angle first, feature 2: Simone tries a second angle ---------------------------------------


def stored_first_angle(factory: SessionFactory, brief_id: str) -> tuple[object, ...]:
    with factory() as db:
        row = db.execute(
            sa.text("SELECT first_angle_question, first_angle_failure FROM briefs WHERE id = :id"),
            {"id": brief_id},
        ).one()
    return tuple(row)


def board_card(factory: SessionFactory, brief_id: str) -> CardOut:
    """The card the board shows for the brief, as the API builds it."""
    with factory() as db:
        [summary] = [item for item in list_briefs(db).items if item.id == brief_id]
    return card_for(summary)


def first_round_short() -> FakeLLM:
    """Simone's first angle gets too few facts (3 per page); her second gets enough."""
    return FakeLLM(claims_per_source_by_question={ANGLE_QUESTION: 3})


class TestSecondAngle:
    def test_a_first_angle_with_too_few_facts_gets_a_second_try_that_passes(
        self, factory: SessionFactory
    ) -> None:
        llm = first_round_short()
        search = two_sources()
        brief_id, probe = probed_run(factory, llm, search)
        record = load(factory, brief_id)
        assert (record.status, record.passed) == ("complete", True)
        assert stored_angle(factory, brief_id) == (SECOND_ANGLE_QUESTION, "simone", 2)
        assert stored_first_angle(factory, brief_id) == (ANGLE_QUESTION, "Not enough facts found")
        assert record.brief is not None
        assert record.brief.angle_question == SECOND_ANGLE_QUESTION
        # The second angle comes from the same scan: no new scan, one more research round.
        assert search.asked == SCAN_QUERIES + QUERIES + QUERIES
        first_choice, second_choice = llm.choose_users
        assert "<first_angle>" not in first_choice
        assert (
            f"<first_angle>\n<question>{ANGLE_QUESTION}</question>\n"
            "<failure>Not enough facts found</failure>\n</first_angle>"
        ) in second_choice
        assert second_choice.split("<scan>")[1] == first_choice.split("<scan>")[1]
        first_target, second_target = llm.target_users
        assert f"<question>{ANGLE_QUESTION}</question>" in first_target
        assert f"<question>{SECOND_ANGLE_QUESTION}</question>" in second_target
        # The card goes back to step 2 as soon as the second angle is being chosen.
        assert ("choose-second-angle", "searching_sources") in probe.seen
        assert probe.steps() == [*ALL_KEYS[:3], *ALL_KEYS[1:]]
        assert stored_step(factory, brief_id) is None

    def test_a_first_angle_with_no_usable_sources_gets_a_second_try(
        self, factory: SessionFactory
    ) -> None:
        # Every page's extract call fails for the first question only.
        llm = FakeLLM(
            extract_errors_by_question={
                ANGLE_QUESTION: LLMCallError("extract", "http", "busy", 503)
            }
        )
        brief_id = run_topic(factory, TOPIC, llm, two_sources())
        record = load(factory, brief_id)
        assert (record.status, record.passed) == ("complete", True)
        assert stored_angle(factory, brief_id) == (SECOND_ANGLE_QUESTION, "simone", 2)
        assert stored_first_angle(factory, brief_id) == (ANGLE_QUESTION, "No usable sources found")

    def test_two_short_angles_fail_naming_the_second_and_keeping_the_first(
        self, factory: SessionFactory
    ) -> None:
        llm = FakeLLM(claims_per_source=3)
        brief_id = run_topic(factory, TOPIC, llm, two_sources())
        record = load(factory, brief_id)
        assert (record.status, record.error_detail) == (
            "insufficient", "6 claims extracted (needs 8)",
        )  # fmt: skip
        assert stored_angle(factory, brief_id) == (SECOND_ANGLE_QUESTION, "simone", 2)
        assert stored_first_angle(factory, brief_id) == (ANGLE_QUESTION, "Not enough facts found")
        card = board_card(factory, brief_id)
        assert card.reason == f"Not enough facts to answer: {SECOND_ANGLE_QUESTION}"
        # The cap is one retry: two angle choices and two research rounds, never a third.
        assert len(llm.choose_users) == 2
        assert len(llm.target_users) == 2

    def test_the_second_rounds_shortfall_is_the_one_reported(self, factory: SessionFactory) -> None:
        llm = FakeLLM(
            claims_per_source_by_question={ANGLE_QUESTION: 3},
            extract_errors_by_question={
                SECOND_ANGLE_QUESTION: LLMCallError("extract", "http", "busy", 503)
            },
        )
        brief_id = run_topic(factory, TOPIC, llm, two_sources())
        record = load(factory, brief_id)
        assert (record.status, record.error_detail) == (
            "insufficient",
            "no usable sources; 2 sources failed: openrouter:extract: http (503)",
        )
        assert board_card(factory, brief_id).reason == (
            f"Not enough usable sources for: {SECOND_ANGLE_QUESTION}"
        )
        assert stored_first_angle(factory, brief_id) == (ANGLE_QUESTION, "Not enough facts found")

    def test_an_owners_question_that_comes_up_short_gets_one_round_only(
        self, factory: SessionFactory
    ) -> None:
        llm = FakeLLM(claims_per_source=3)
        search = two_sources()
        brief_id = run_topic(factory, OWNER_TOPIC, llm, search)
        record = load(factory, brief_id)
        assert (record.status, record.error_detail) == (
            "insufficient", "6 claims extracted (needs 8)",
        )  # fmt: skip
        assert stored_angle(factory, brief_id) == (OWNER_TOPIC, "owner", 1)
        assert stored_first_angle(factory, brief_id) == (None, None)
        assert llm.choose_users == []
        assert len(llm.target_users) == 1
        assert search.asked == QUERIES

    def test_a_model_error_in_the_first_round_is_an_error_with_no_retry(
        self, factory: SessionFactory
    ) -> None:
        llm = FakeLLM(cross_error=LLMCallError("cross_check", "http", "boom", 500))
        brief_id = run_topic(factory, TOPIC, llm, two_sources())
        record = load(factory, brief_id)
        assert (record.status, record.error_detail) == (
            "error", "openrouter:cross_check: http (500)",
        )  # fmt: skip
        assert stored_angle(factory, brief_id) == (ANGLE_QUESTION, "simone", 1)
        assert stored_first_angle(factory, brief_id) == (None, None)
        assert len(llm.choose_users) == 1
        assert len(llm.target_users) == 1

    def test_a_brief_that_stopped_running_gets_no_second_round(
        self, factory: SessionFactory, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def no_longer_running(*args: object, **kwargs: object) -> bool:
            return False

        monkeypatch.setattr("agents.research.pipeline.run.set_second_angle", no_longer_running)
        llm = first_round_short()
        brief_id = run_topic(factory, TOPIC, llm, two_sources())
        assert load(factory, brief_id).status == "running"  # left as it is: stopped quietly
        assert len(llm.choose_users) == 2
        assert len(llm.target_users) == 1

    def test_the_second_rounds_stages_and_both_angles_are_on_the_trace(
        self, factory: SessionFactory
    ) -> None:
        tracer = RecordingTracer()
        run_topic(factory, TOPIC, first_round_short(), two_sources(), tracer)
        root = tracer.root
        assert root is not None
        names = [c.name for c in root.children]
        second = names.index("choose-second-angle")
        assert names[second : second + 3] == [
            "choose-second-angle", "second-target-queries", "search-sources",
        ]  # fmt: skip
        assert names.count("target-queries") == 1
        for name in ("choose-second-angle", "second-target-queries"):
            step = step_for_stage(name)
            assert step is not None and step.number == 2
        choose = root.child("choose-second-angle")
        assert choose.input == {
            "topic": TOPIC,
            "today": "2026-11-24",
            "first_angle": {"question": ANGLE_QUESTION, "failure": "Not enough facts found"},
        }
        assert choose.output == {"question": SECOND_ANGLE_QUESTION}
        assert choose.metadata["prompt"] == "simone/choose_angle"
        target = root.child("second-target-queries")
        assert target.input == {"question": SECOND_ANGLE_QUESTION, "today": "2026-11-24"}
        assert root.metadata["second_angle"] == {
            "first_question": ANGLE_QUESTION,
            "first_failure": "Not enough facts found",
            "first_error_detail": "6 claims extracted (needs 8)",
            "question": SECOND_ANGLE_QUESTION,
        }
        assert isinstance(root.metadata["angle"], dict)
        assert root.metadata["angle"]["question"] == ANGLE_QUESTION
