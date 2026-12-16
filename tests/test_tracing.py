"""Tracer seam: the no-op tracer, the failure guard, and the Langfuse implementation."""

import json
import logging
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass

import pytest
from langfuse import Langfuse
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from core.db.briefs_repo import Origin, TopicType
from core.tracing import (
    EXCERPT_CHARS,
    GuardedTracer,
    JsonValue,
    LangfusePostDraftTracer,
    LangfuseScriptTracer,
    LangfuseTracer,
    LangfuseVideoTracer,
    NoopPostDraftTracer,
    NoopScriptTracer,
    NoopTracer,
    NoopVideoTracer,
    RunSpan,
    Score,
    Span,
    StageKind,
    StepScore,
    excerpt,
)

SCORE = Score("n", 1.0, "NUMERIC", None, {}, "id")
STEP_SCORE = StepScore("judge-true", "pass", "why", {}, "id-C1", "step-1")


class TestExcerpt:
    def test_short_text_is_kept(self) -> None:
        assert excerpt("a short page") == "a short page"

    def test_long_text_is_cut_to_the_limit(self) -> None:
        cut = excerpt("word " * 1000)
        assert EXCERPT_CHARS == 500
        assert len(cut) <= EXCERPT_CHARS
        assert cut.startswith("word word")

    def test_whitespace_is_collapsed(self) -> None:
        assert excerpt("a \n\n  b\t c") == "a b c"

    def test_custom_limit(self) -> None:
        assert len(excerpt("x" * 100, limit=10)) <= 10


class TestNoopTracer:
    def test_runs_and_stages_do_nothing(self) -> None:
        with NoopTracer().run(topic="t", origin="api", brief_id="b1") as run:
            assert run.trace_id is None
            run.set_topic_type("current")
            run.set_output({"a": 1})
            with run.stage("s", "chain", input={"x": 1}) as stage:
                stage.set_output(1)
                stage.set_metadata({"k": "v"})
                stage.mark_error("boom")
        NoopTracer().send_scores("t", [SCORE])


class ExplodingSpan:
    """Every call fails, as a broken Langfuse integration might."""

    @property
    def step_id(self) -> str | None:
        raise RuntimeError("step_id")

    def set_output(self, output: JsonValue) -> None:
        raise RuntimeError("set_output")

    def set_metadata(self, metadata: Mapping[str, JsonValue]) -> None:
        raise RuntimeError("set_metadata")

    def mark_error(self, message: str) -> None:
        raise RuntimeError("mark_error")

    @property
    def trace_id(self) -> str | None:
        raise RuntimeError("trace_id")

    def set_topic_type(self, topic_type: TopicType) -> None:
        raise RuntimeError("set_topic_type")

    def stage(
        self,
        name: str,
        kind: StageKind,
        *,
        input: JsonValue,
        metadata: Mapping[str, JsonValue] | None = None,
    ) -> AbstractContextManager[Span]:
        raise RuntimeError("stage")


class ExplodingOnEnter:
    def __enter__(self) -> RunSpan:
        raise RuntimeError("enter")

    def __exit__(self, *args: object) -> None:
        raise RuntimeError("exit")


class ExplodingOnExit:
    def __enter__(self) -> RunSpan:
        return ExplodingSpan()

    def __exit__(self, *args: object) -> None:
        raise RuntimeError("exit")


@dataclass
class BrokenTracer:
    """``manager`` is what ``run`` returns; ``None`` makes ``run`` itself raise."""

    manager: AbstractContextManager[RunSpan] | None

    def run(
        self, *, topic: str, origin: Origin | None, brief_id: str
    ) -> AbstractContextManager[RunSpan]:
        if self.manager is None:
            raise RuntimeError("run")
        return self.manager

    def send_scores(self, trace_id: str, scores: Sequence[Score]) -> None:
        raise RuntimeError("send_scores")

    def send_step_scores(self, trace_id: str, scores: Sequence[StepScore]) -> None:
        raise RuntimeError("send_step_scores")


class TestGuardedTracer:
    @pytest.mark.parametrize(
        "manager", [None, ExplodingOnEnter(), ExplodingOnExit()], ids=["run", "enter", "exit"]
    )
    def test_every_tracer_failure_is_swallowed(
        self, manager: AbstractContextManager[RunSpan] | None, caplog: pytest.LogCaptureFixture
    ) -> None:
        tracer = GuardedTracer(BrokenTracer(manager))
        with caplog.at_level(logging.WARNING):
            with tracer.run(topic="t", origin="api", brief_id="b") as run:
                assert run.trace_id is None
                assert run.step_id is None
                run.set_topic_type("current")
                run.set_output({})
                run.set_metadata({})
                run.mark_error("x")
                with run.stage("s", "retriever", input=1, metadata={"k": 1}) as stage:
                    stage.set_output(1)
                    stage.set_metadata({})
                    stage.mark_error("x")
                    assert stage.step_id is None
            tracer.send_scores("trace", [SCORE])
            tracer.send_step_scores("trace", [STEP_SCORE])
        assert "tracing" in caplog.text

    def test_body_exceptions_still_propagate(self) -> None:
        tracer = GuardedTracer(NoopTracer())
        with (
            pytest.raises(ValueError, match="mine"),
            tracer.run(topic="t", origin="api", brief_id="b") as run,
            run.stage("s", "chain", input=1),
        ):
            raise ValueError("mine")


SpanFixture = tuple[InMemorySpanExporter, LangfuseTracer, list[dict[str, object]]]


@pytest.fixture
def spans_and_tracer(monkeypatch: pytest.MonkeyPatch) -> Iterator[SpanFixture]:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    langfuse = Langfuse(
        public_key=f"pk-lf-unit-{uuid.uuid4().hex}",  # one client per key, so one per test
        secret_key="sk-lf-unit-test",
        base_url="http://127.0.0.1:9",
        tracer_provider=provider,
        should_export_span=lambda span: False,  # nothing goes to the network
    )
    created: list[dict[str, object]] = []

    def fake_create_score(**kwargs: object) -> None:
        created.append(dict(kwargs))

    monkeypatch.setattr(langfuse, "create_score", fake_create_score)
    yield exporter, LangfuseTracer(langfuse), created
    langfuse.shutdown()


def attrs(span: ReadableSpan) -> dict[str, object]:
    return dict(span.attributes or {})


def by_name(exporter: InMemorySpanExporter) -> dict[str, ReadableSpan]:
    return {span.name: span for span in exporter.get_finished_spans()}


class TestLangfuseTracer:
    def test_run_is_a_named_chain_with_explicit_input_output_and_tags(
        self, spans_and_tracer: SpanFixture
    ) -> None:
        exporter, tracer, _ = spans_and_tracer
        with tracer.run(topic="why we procrastinate", origin="experiment", brief_id="b_1") as run:
            assert run.trace_id is not None
            assert len(run.trace_id) == 32
            run.set_topic_type("current")
            run.set_output({"status": "complete"})
        a = attrs(by_name(exporter)["simone-research-brief"])
        assert a["langfuse.observation.type"] == "chain"
        assert a["langfuse.trace.name"] == "simone-research-brief"
        assert json.loads(str(a["langfuse.observation.input"])) == {"topic": "why we procrastinate"}
        assert json.loads(str(a["langfuse.observation.output"])) == {"status": "complete"}
        tags = a["langfuse.trace.tags"]
        assert isinstance(tags, tuple)
        assert set(tags) == {"origin:experiment", "topic_type:current"}
        assert json.loads(str(a["langfuse.trace.metadata.brief_id"])) == "b_1"
        assert json.loads(str(a["langfuse.trace.metadata.origin"])) == "experiment"
        assert json.loads(str(a["langfuse.trace.metadata.topic_type"])) == "current"

    def test_stages_nest_under_the_run_with_their_types(
        self, spans_and_tracer: SpanFixture
    ) -> None:
        exporter, tracer, _ = spans_and_tracer
        with tracer.run(topic="t", origin="api", brief_id="b") as run:
            with run.stage("search-sources", "retriever", input={"queries": ["q"]}) as stage:
                stage.set_output({"sources": []})
                stage.set_metadata({"excerpts": {"S1": "text"}})
            with run.stage("verify-quotes", "guardrail", input={"claims": 1}):
                pass
        spans = by_name(exporter)
        search = spans["search-sources"]
        assert search.parent is not None
        assert search.parent.span_id == spans["simone-research-brief"].context.span_id
        assert attrs(search)["langfuse.observation.type"] == "retriever"
        assert json.loads(str(attrs(search)["langfuse.observation.input"])) == {"queries": ["q"]}
        assert json.loads(str(attrs(search)["langfuse.observation.metadata.excerpts"])) == {
            "S1": "text"
        }
        assert attrs(spans["verify-quotes"])["langfuse.observation.type"] == "guardrail"

    def test_failed_stage_is_marked_error_and_the_exception_propagates(
        self, spans_and_tracer: SpanFixture
    ) -> None:
        exporter, tracer, _ = spans_and_tracer
        with (
            pytest.raises(ValueError, match="x"),
            tracer.run(topic="t", origin="api", brief_id="b") as run,
            run.stage("plan-topic", "chain", input=1),
        ):
            raise ValueError("x")
        assert attrs(by_name(exporter)["plan-topic"])["langfuse.observation.level"] == "ERROR"

    def test_scores_are_sent_on_the_trace_with_their_fields(
        self, spans_and_tracer: SpanFixture
    ) -> None:
        _, tracer, created = spans_and_tracer
        tracer.send_scores(
            "a" * 32,
            [
                Score("Format check", 1.0, "BOOLEAN", None, {}, "a-m1"),
                Score(
                    "Quote drop rate", 0.25, "NUMERIC", "S1: 2 of 8", {"source_id": "S1"}, "a-s1"
                ),
            ],
        )
        assert created == [
            {
                "name": "Format check", "value": 1.0, "data_type": "BOOLEAN", "comment": None,
                "metadata": {}, "score_id": "a-m1", "trace_id": "a" * 32,
            },
            {
                "name": "Quote drop rate", "value": 0.25, "data_type": "NUMERIC",
                "comment": "S1: 2 of 8", "metadata": {"source_id": "S1"}, "score_id": "a-s1",
                "trace_id": "a" * 32,
            },
        ]  # fmt: skip

    def test_a_stage_reports_its_observation_id_as_its_step_id(
        self, spans_and_tracer: SpanFixture
    ) -> None:
        exporter, tracer, _ = spans_and_tracer
        with (
            tracer.run(topic="t", origin="api", brief_id="b") as run,
            run.stage("fact C1", "span", input={"claim_id": "C1"}) as stage,
        ):
            step_id = stage.step_id
        span = by_name(exporter)["fact C1"]
        assert step_id == format(span.context.span_id, "016x")

    def test_step_scores_are_categorical_scores_on_their_step(
        self, spans_and_tracer: SpanFixture
    ) -> None:
        _, tracer, created = spans_and_tracer
        tracer.send_step_scores(
            "a" * 32,
            [
                StepScore(
                    "judge-true", "fail", "No source says so.", {"source": "gate"}, "a-C3", "s3"
                )
            ],
        )
        assert created == [
            {
                "name": "judge-true", "value": "fail", "trace_id": "a" * 32,
                "observation_id": "s3", "data_type": "CATEGORICAL",
                "comment": "No source says so.", "metadata": {"source": "gate"},
                "score_id": "a-C3",
            }
        ]  # fmt: skip

    def test_disabled_langfuse_gives_no_trace_id(self) -> None:
        langfuse = Langfuse(
            public_key=f"pk-lf-disabled-{uuid.uuid4().hex}",
            secret_key="sk-lf-disabled",
            base_url="http://127.0.0.1:9",
            tracing_enabled=False,
        )
        with LangfuseTracer(langfuse).run(topic="t", origin="api", brief_id="b") as run:
            assert run.trace_id is None
        langfuse.shutdown()


ScriptSpanFixture = tuple[InMemorySpanExporter, Langfuse]


@pytest.fixture
def script_spans() -> Iterator[ScriptSpanFixture]:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    langfuse = Langfuse(
        public_key=f"pk-lf-unit-{uuid.uuid4().hex}",
        secret_key="sk-lf-unit-test",
        base_url="http://127.0.0.1:9",
        tracer_provider=provider,
        should_export_span=lambda span: False,
    )
    yield exporter, langfuse
    langfuse.shutdown()


class TestScriptTracer:
    """One trace per board script, named ``simone-write-script`` and tagged ``origin:api``."""

    def test_noop_records_nothing(self) -> None:
        with NoopScriptTracer().trace_script(
            brief_id="b_1", topic="t", prompt_version=3, model="m"
        ) as trace:
            assert trace.trace_id is None
            trace.set_output({"status": "ready"})
            trace.mark_error("x")

    def test_langfuse_trace_has_its_name_tag_and_metadata(
        self, script_spans: ScriptSpanFixture
    ) -> None:
        exporter, langfuse = script_spans
        with LangfuseScriptTracer(langfuse).trace_script(
            brief_id="b_1", topic="why cats", prompt_version=7, model="openai/gpt"
        ) as trace:
            assert trace.trace_id is not None
            trace.set_output({"status": "ready"})
        a = attrs(by_name(exporter)["simone-write-script"])
        assert a["langfuse.trace.name"] == "simone-write-script"
        assert json.loads(str(a["langfuse.observation.input"])) == {
            "brief_id": "b_1",
            "topic": "why cats",
        }
        assert json.loads(str(a["langfuse.observation.output"])) == {"status": "ready"}
        tags = a["langfuse.trace.tags"]
        assert isinstance(tags, tuple)
        assert set(tags) == {"origin:api"}
        assert json.loads(str(a["langfuse.trace.metadata.brief_id"])) == "b_1"
        assert json.loads(str(a["langfuse.trace.metadata.prompt_version"])) == "7"
        assert json.loads(str(a["langfuse.trace.metadata.model"])) == "openai/gpt"

    def test_a_trace_that_cannot_open_still_runs_the_script(
        self, script_spans: ScriptSpanFixture, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, langfuse = script_spans

        def broken(**kwargs: object) -> None:
            raise RuntimeError("tracing down")

        monkeypatch.setattr(langfuse, "start_as_current_observation", broken)
        ran = False
        with LangfuseScriptTracer(langfuse).trace_script(
            brief_id="b", topic="t", prompt_version=1, model="m"
        ) as trace:
            ran = True
            assert trace.trace_id is None
        assert ran


class TestPostDraftTracer:
    """One trace per post draft, named ``simone-write-post`` and tagged ``origin:api``."""

    def test_noop_records_nothing(self) -> None:
        with NoopPostDraftTracer().trace_post_draft(
            brief_id="b_1", topic="t", prompt_version=3, model="m"
        ) as trace:
            assert trace.trace_id is None
            trace.set_output({"status": "ready"})
            trace.mark_error("x")

    def test_langfuse_trace_has_its_own_name_tag_and_metadata(
        self, script_spans: ScriptSpanFixture
    ) -> None:
        exporter, langfuse = script_spans
        with LangfusePostDraftTracer(langfuse).trace_post_draft(
            brief_id="b_1", topic="why cats", prompt_version=2, model="openai/gpt"
        ) as trace:
            assert trace.trace_id is not None
            trace.set_output({"status": "ready"})
        a = attrs(by_name(exporter)["simone-write-post"])
        assert a["langfuse.trace.name"] == "simone-write-post"
        assert json.loads(str(a["langfuse.observation.input"])) == {
            "brief_id": "b_1",
            "topic": "why cats",
        }
        tags = a["langfuse.trace.tags"]
        assert isinstance(tags, tuple)
        assert set(tags) == {"origin:api"}
        assert json.loads(str(a["langfuse.trace.metadata.prompt_version"])) == "2"


class TestVideoTracer:
    """One trace per video, named ``simone-make-video`` and tagged ``origin:api``; the steps and
    the hand-written call spans nest inside it."""

    def test_noop_records_nothing(self) -> None:
        with NoopVideoTracer().trace_video(brief_id="b_1", topic="t") as trace:
            assert trace.trace_id is None
            with trace.stage("voicing", "chain", input={}):
                pass

    def test_a_video_trace_can_have_its_own_name(self, script_spans: ScriptSpanFixture) -> None:
        exporter, langfuse = script_spans
        tracer = LangfuseVideoTracer(langfuse, trace_name="simone-make-3d-video")
        with tracer.trace_video(brief_id="b_1", topic="pistons") as trace:
            trace.set_output({"status": "ready"})
        root = attrs(by_name(exporter)["simone-make-3d-video"])
        assert root["langfuse.trace.name"] == "simone-make-3d-video"

    def test_langfuse_trace_has_its_name_tag_brief_and_nested_spans(
        self, script_spans: ScriptSpanFixture
    ) -> None:
        exporter, langfuse = script_spans
        with LangfuseVideoTracer(langfuse).trace_video(brief_id="b_1", topic="why cats") as trace:
            assert trace.trace_id is not None
            with (
                trace.stage("voicing", "chain", input={"brief_id": "b_1"}),
                trace.stage("voice", "span", input={"characters": 10}) as call,
            ):
                call.set_output({"cost_usd": 0.0003})
            trace.set_output({"status": "ready"})
        spans = by_name(exporter)
        root = attrs(spans["simone-make-video"])
        assert root["langfuse.trace.name"] == "simone-make-video"
        tags = root["langfuse.trace.tags"]
        assert isinstance(tags, tuple)
        assert set(tags) == {"origin:api"}
        assert json.loads(str(root["langfuse.trace.metadata.brief_id"])) == "b_1"
        step, voice = spans["voicing"], spans["voice"]
        assert voice.parent is not None and step.parent is not None
        assert voice.parent.span_id == step.context.span_id
        assert step.parent.span_id == spans["simone-make-video"].context.span_id
