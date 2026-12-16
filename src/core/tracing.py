"""Langfuse run tracing behind a small seam.

The pipeline talks to a ``Tracer``: it opens one ``run`` (the trace), nests a ``stage`` inside it
for each pipeline step, and sends scores once the brief is saved (on the trace, or on one step).
``LangfuseTracer`` is the real implementation and reuses the Langfuse client that ``LLMClient``
created (so the OpenAI wrapper's generations nest under the stage that is open). ``NoopTracer`` is
the default for tests.
``GuardedTracer`` wraps any tracer so that a tracing failure is logged and never reaches the run.

Every observation gets an explicit input and output. Page text never goes in: use ``excerpt``.
"""

import logging
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, ExitStack, contextmanager, nullcontext
from dataclasses import dataclass
from typing import Literal, Protocol

from langfuse import (
    Langfuse,
    LangfuseChain,
    LangfuseGuardrail,
    LangfuseRetriever,
    LangfuseSpan,
    propagate_attributes,
)

from core.db.briefs_repo import Origin, TopicType

logger = logging.getLogger(__name__)

TRACE_NAME = "simone-research-brief"
EXCERPT_CHARS = 500
_NO_TRACE = "0" * 32  # what a disabled Langfuse client reports as its trace id

type JsonValue = str | int | float | bool | Sequence[JsonValue] | Mapping[str, JsonValue] | None
StageKind = Literal["chain", "retriever", "guardrail", "span"]
ScoreType = Literal["BOOLEAN", "NUMERIC"]


def excerpt(text: str, limit: int = EXCERPT_CHARS) -> str:
    """The start of ``text`` with whitespace collapsed, at most ``limit`` characters."""
    return " ".join(text.split())[:limit]


@dataclass(frozen=True)
class Score:
    name: str
    value: float  # BOOLEAN scores use 1.0 / 0.0
    data_type: ScoreType
    comment: str | None
    metadata: Mapping[str, JsonValue]
    score_id: str  # deterministic, so a repeated send updates the score instead of duplicating


@dataclass(frozen=True)
class StepScore:
    """A categorical grade on one step (observation) of a trace, e.g. a judge's verdict on a
    ``fact Cn`` step. No score config is attached: the pipeline never creates configs."""

    name: str
    value: str  # a category label, e.g. "pass" / "unsure" / "fail"
    comment: str | None
    metadata: Mapping[str, JsonValue]
    score_id: str  # deterministic, so a repeated send updates the score instead of duplicating
    step_id: str


class Span(Protocol):
    @property
    def step_id(self) -> str | None: ...  # the observation id; None when nothing is recorded
    def set_output(self, output: JsonValue) -> None: ...
    def set_metadata(self, metadata: Mapping[str, JsonValue]) -> None: ...
    def mark_error(self, message: str) -> None: ...


class RunSpan(Span, Protocol):
    @property
    def trace_id(self) -> str | None: ...
    def set_topic_type(self, topic_type: TopicType) -> None: ...
    def stage(
        self,
        name: str,
        kind: StageKind,
        *,
        input: JsonValue,
        metadata: Mapping[str, JsonValue] | None = None,
    ) -> AbstractContextManager[Span]: ...


class Tracer(Protocol):
    def run(
        self, *, topic: str, origin: Origin | None, brief_id: str
    ) -> AbstractContextManager[RunSpan]: ...
    def send_scores(self, trace_id: str, scores: Sequence[Score]) -> None: ...
    def send_step_scores(self, trace_id: str, scores: Sequence[StepScore]) -> None: ...


class NoopSpan:
    @property
    def step_id(self) -> str | None:
        return None

    def set_output(self, output: JsonValue) -> None:
        pass

    def set_metadata(self, metadata: Mapping[str, JsonValue]) -> None:
        pass

    def mark_error(self, message: str) -> None:
        pass


class NoopRunSpan(NoopSpan):
    @property
    def trace_id(self) -> str | None:
        return None

    def set_topic_type(self, topic_type: TopicType) -> None:
        pass

    def stage(
        self,
        name: str,
        kind: StageKind,
        *,
        input: JsonValue,
        metadata: Mapping[str, JsonValue] | None = None,
    ) -> AbstractContextManager[Span]:
        return nullcontext(NoopSpan())


class NoopTracer:
    """Records nothing. The default when no tracing is wanted (and in most tests)."""

    def run(
        self, *, topic: str, origin: Origin | None, brief_id: str
    ) -> AbstractContextManager[RunSpan]:
        return nullcontext(NoopRunSpan())

    def send_scores(self, trace_id: str, scores: Sequence[Score]) -> None:
        pass

    def send_step_scores(self, trace_id: str, scores: Sequence[StepScore]) -> None:
        pass


# --- the failure guard ---------------------------------------------------------------------


def _safe(what: str, call: Callable[[], None]) -> None:
    try:
        call()
    except Exception:
        logger.warning("tracing: %s failed", what, exc_info=True)


def _close(manager: AbstractContextManager[object], what: str) -> None:
    try:
        manager.__exit__(None, None, None)
    except Exception:
        logger.warning("tracing: could not close %s", what, exc_info=True)


class _GuardedSpan:
    def __init__(self, inner: Span) -> None:
        self._inner = inner

    @property
    def step_id(self) -> str | None:
        try:
            return self._inner.step_id
        except Exception:
            logger.warning("tracing: step_id failed", exc_info=True)
            return None

    def set_output(self, output: JsonValue) -> None:
        _safe("set_output", lambda: self._inner.set_output(output))

    def set_metadata(self, metadata: Mapping[str, JsonValue]) -> None:
        _safe("set_metadata", lambda: self._inner.set_metadata(metadata))

    def mark_error(self, message: str) -> None:
        _safe("mark_error", lambda: self._inner.mark_error(message))


@contextmanager
def _guarded[S: Span, H: Span](
    open_: Callable[[], AbstractContextManager[S]],
    wrap: Callable[[S], H],
    fallback: H,
    what: str,
) -> Iterator[H]:
    """Enter ``open_()``; if tracing fails to open, run the body on ``fallback`` instead."""
    manager: AbstractContextManager[S] | None = None
    handle = fallback
    try:
        candidate = open_()
        entered = candidate.__enter__()
        manager = candidate
        handle = wrap(entered)
    except Exception:
        logger.warning("tracing: could not open %s", what, exc_info=True)
    try:
        yield handle
    except BaseException as error:
        handle.mark_error(type(error).__name__)
        raise
    finally:
        if manager is not None:
            _close(manager, what)


class _GuardedRun(_GuardedSpan):
    def __init__(self, inner: RunSpan) -> None:
        super().__init__(inner)
        self._run = inner

    @property
    def trace_id(self) -> str | None:
        try:
            return self._run.trace_id
        except Exception:
            logger.warning("tracing: trace_id failed", exc_info=True)
            return None

    def set_topic_type(self, topic_type: TopicType) -> None:
        _safe("set_topic_type", lambda: self._run.set_topic_type(topic_type))

    def stage(
        self,
        name: str,
        kind: StageKind,
        *,
        input: JsonValue,
        metadata: Mapping[str, JsonValue] | None = None,
    ) -> AbstractContextManager[Span]:
        return _guarded(
            lambda: self._run.stage(name, kind, input=input, metadata=metadata),
            _GuardedSpan,
            _GuardedSpan(NoopSpan()),
            f"stage {name}",
        )


class GuardedTracer:
    """Wraps a tracer so none of its failures reach the caller (they are logged instead)."""

    def __init__(self, inner: Tracer) -> None:
        self._inner = inner

    def run(
        self, *, topic: str, origin: Origin | None, brief_id: str
    ) -> AbstractContextManager[RunSpan]:
        return _guarded(
            lambda: self._inner.run(topic=topic, origin=origin, brief_id=brief_id),
            _GuardedRun,
            _GuardedRun(NoopRunSpan()),
            "run",
        )

    def send_scores(self, trace_id: str, scores: Sequence[Score]) -> None:
        _safe("send_scores", lambda: self._inner.send_scores(trace_id, scores))

    def send_step_scores(self, trace_id: str, scores: Sequence[StepScore]) -> None:
        _safe("send_step_scores", lambda: self._inner.send_step_scores(trace_id, scores))


# --- Langfuse ------------------------------------------------------------------------------

type _Observation = LangfuseChain | LangfuseRetriever | LangfuseGuardrail | LangfuseSpan


class _LangfuseSpan:
    def __init__(self, observation: _Observation) -> None:
        self._observation = observation

    @property
    def step_id(self) -> str | None:
        return self._observation.id

    def set_output(self, output: JsonValue) -> None:
        self._observation.update(output=output)

    def set_metadata(self, metadata: Mapping[str, JsonValue]) -> None:
        self._observation.update(metadata=dict(metadata))

    def mark_error(self, message: str) -> None:
        self._observation.update(level="ERROR", status_message=message)


class _LangfuseRun(_LangfuseSpan):
    def __init__(self, langfuse: Langfuse, root: _Observation, stack: ExitStack) -> None:
        super().__init__(root)
        self._langfuse = langfuse
        self._root = root
        self._stack = stack

    @property
    def trace_id(self) -> str | None:
        trace_id = self._root.trace_id
        return None if trace_id == _NO_TRACE else trace_id

    def set_topic_type(self, topic_type: TopicType) -> None:
        # Tags merge with the origin tag; both reach the root and every observation opened later.
        self._stack.enter_context(
            propagate_attributes(
                tags=[f"topic_type:{topic_type}"], metadata={"topic_type": topic_type}
            )
        )

    def stage(
        self,
        name: str,
        kind: StageKind,
        *,
        input: JsonValue,
        metadata: Mapping[str, JsonValue] | None = None,
    ) -> AbstractContextManager[Span]:
        return self._stage(name, kind, input, dict(metadata) if metadata else None)

    @contextmanager
    def _stage(
        self, name: str, kind: StageKind, input: JsonValue, metadata: dict[str, JsonValue] | None
    ) -> Iterator[Span]:
        with _open(self._langfuse, name, kind, input, metadata) as observation:
            span = _LangfuseSpan(observation)
            try:
                yield span
            except BaseException as error:
                span.mark_error(type(error).__name__)
                raise


def _open(
    langfuse: Langfuse,
    name: str,
    kind: StageKind,
    input: JsonValue,
    metadata: dict[str, JsonValue] | None,
) -> AbstractContextManager[_Observation]:
    if kind == "retriever":
        return langfuse.start_as_current_observation(
            name=name, as_type="retriever", input=input, metadata=metadata
        )
    if kind == "guardrail":
        return langfuse.start_as_current_observation(
            name=name, as_type="guardrail", input=input, metadata=metadata
        )
    if kind == "span":
        return langfuse.start_as_current_observation(
            name=name, as_type="span", input=input, metadata=metadata
        )
    return langfuse.start_as_current_observation(
        name=name, as_type="chain", input=input, metadata=metadata
    )


class LangfuseTracer:
    """Traces to Langfuse through the given client (the one ``LLMClient`` created)."""

    def __init__(self, langfuse: Langfuse) -> None:
        self._langfuse = langfuse

    def run(
        self, *, topic: str, origin: Origin | None, brief_id: str
    ) -> AbstractContextManager[RunSpan]:
        return self._run(topic, origin, brief_id)

    @contextmanager
    def _run(self, topic: str, origin: Origin | None, brief_id: str) -> Iterator[RunSpan]:
        tags = [f"origin:{origin}"] if origin is not None else None
        metadata = {"brief_id": brief_id}
        if origin is not None:
            metadata["origin"] = origin
        with ExitStack() as stack:
            # Wrapping the root's creation, so the trace name and tags are on every observation.
            stack.enter_context(
                propagate_attributes(trace_name=TRACE_NAME, tags=tags, metadata=metadata)
            )
            root = stack.enter_context(
                self._langfuse.start_as_current_observation(
                    name=TRACE_NAME, as_type="chain", input={"topic": topic}
                )
            )
            yield _LangfuseRun(self._langfuse, root, stack)

    def send_scores(self, trace_id: str, scores: Sequence[Score]) -> None:
        for score in scores:
            self._langfuse.create_score(
                name=score.name,
                value=score.value,
                trace_id=trace_id,
                data_type=score.data_type,
                comment=score.comment,
                metadata=dict(score.metadata),
                score_id=score.score_id,
            )

    def send_step_scores(self, trace_id: str, scores: Sequence[StepScore]) -> None:
        for score in scores:
            self._langfuse.create_score(
                name=score.name,
                value=score.value,
                trace_id=trace_id,
                observation_id=score.step_id,
                data_type="CATEGORICAL",
                comment=score.comment,
                metadata=dict(score.metadata),
                score_id=score.score_id,
            )


# --- board scripts ----------------------------------------------------------------------------

SCRIPT_TRACE_NAME = "simone-write-script"


class ScriptTrace(Protocol):
    """The trace of one board script (a ``RunSpan`` satisfies it)."""

    @property
    def trace_id(self) -> str | None: ...
    def set_output(self, output: JsonValue) -> None: ...
    def mark_error(self, message: str) -> None: ...


class ScriptTracer(Protocol):
    def trace_script(
        self, *, brief_id: str, topic: str, prompt_version: int, model: str
    ) -> AbstractContextManager[ScriptTrace]: ...


class NoopScriptTracer:
    """Records nothing (tests)."""

    def trace_script(
        self, *, brief_id: str, topic: str, prompt_version: int, model: str
    ) -> AbstractContextManager[ScriptTrace]:
        return nullcontext(NoopRunSpan())


class LangfuseScriptTracer:
    """One Langfuse trace per board script (ADR 0039): named ``simone-write-script``, tagged
    ``origin:api``, with the brief id, prompt version and model as metadata. It is never part of
    an experiment run, so the review page, the judges and the answer key never see it.

    Give it the scriptwriter ``LLMClient``'s own Langfuse client, so the model call nests under
    the trace. A tracing failure is logged and never stops the script.
    """

    def __init__(self, langfuse: Langfuse, *, trace_name: str = SCRIPT_TRACE_NAME) -> None:
        self._langfuse = langfuse
        self._trace_name = trace_name

    def trace_script(
        self, *, brief_id: str, topic: str, prompt_version: int, model: str
    ) -> AbstractContextManager[ScriptTrace]:
        return _guarded(
            lambda: self._open(brief_id, topic, prompt_version, model),
            _GuardedRun,
            _GuardedRun(NoopRunSpan()),
            "script trace",
        )

    @contextmanager
    def _open(
        self, brief_id: str, topic: str, prompt_version: int, model: str
    ) -> Iterator[RunSpan]:
        metadata = {"brief_id": brief_id, "prompt_version": str(prompt_version), "model": model}
        with ExitStack() as stack:
            stack.enter_context(
                propagate_attributes(
                    trace_name=self._trace_name, tags=["origin:api"], metadata=metadata
                )
            )
            root = stack.enter_context(
                self._langfuse.start_as_current_observation(
                    name=self._trace_name,
                    as_type="chain",
                    input={"brief_id": brief_id, "topic": topic},
                )
            )
            yield _LangfuseRun(self._langfuse, root, stack)


# --- board post drafts ------------------------------------------------------------------------

POST_DRAFT_TRACE_NAME = "simone-write-post"

# The trace of one post draft has the same shape as a script's.
PostDraftTrace = ScriptTrace


class PostDraftTracer(Protocol):
    def trace_post_draft(
        self, *, brief_id: str, topic: str, prompt_version: int, model: str
    ) -> AbstractContextManager[PostDraftTrace]: ...


class NoopPostDraftTracer:
    """Records nothing (tests)."""

    def trace_post_draft(
        self, *, brief_id: str, topic: str, prompt_version: int, model: str
    ) -> AbstractContextManager[PostDraftTrace]:
        return nullcontext(NoopRunSpan())


class LangfusePostDraftTracer:
    """One Langfuse trace per post draft: named ``simone-write-post``, tagged ``origin:api``,
    opened exactly as a script's trace is. Give it the publisher ``LLMClient``'s own Langfuse
    client, so the model call nests under the trace."""

    def __init__(self, langfuse: Langfuse) -> None:
        self._script_style_tracer = LangfuseScriptTracer(langfuse, trace_name=POST_DRAFT_TRACE_NAME)

    def trace_post_draft(
        self, *, brief_id: str, topic: str, prompt_version: int, model: str
    ) -> AbstractContextManager[PostDraftTrace]:
        return self._script_style_tracer.trace_script(
            brief_id=brief_id, topic=topic, prompt_version=prompt_version, model=model
        )


# --- board videos -----------------------------------------------------------------------------

VIDEO_TRACE_NAME = "simone-make-video"


class VideoTracer(Protocol):
    """Opens one trace per video. Its steps, and the voice and AI-picture calls, are stages
    inside it (``RunSpan.stage``); the picking calls nest under them through the wrapper."""

    def trace_video(self, *, brief_id: str, topic: str) -> AbstractContextManager[RunSpan]: ...


class NoopVideoTracer:
    """Records nothing (tests)."""

    def trace_video(self, *, brief_id: str, topic: str) -> AbstractContextManager[RunSpan]:
        return nullcontext(NoopRunSpan())


class LangfuseVideoTracer:
    """One Langfuse trace per video: named ``simone-make-video``, tagged ``origin:api``, with the
    brief id as metadata. Give it the picking ``LLMClient``'s own Langfuse client, so the
    picking calls nest under the trace. A tracing failure is logged and never stops the video.
    """

    def __init__(self, langfuse: Langfuse, *, trace_name: str = VIDEO_TRACE_NAME) -> None:
        self._langfuse = langfuse
        self._trace_name = trace_name

    def trace_video(self, *, brief_id: str, topic: str) -> AbstractContextManager[RunSpan]:
        return _guarded(
            lambda: self._open(brief_id, topic),
            _GuardedRun,
            _GuardedRun(NoopRunSpan()),
            "video trace",
        )

    @contextmanager
    def _open(self, brief_id: str, topic: str) -> Iterator[RunSpan]:
        with ExitStack() as stack:
            stack.enter_context(
                propagate_attributes(
                    trace_name=self._trace_name,
                    tags=["origin:api"],
                    metadata={"brief_id": brief_id},
                )
            )
            root = stack.enter_context(
                self._langfuse.start_as_current_observation(
                    name=self._trace_name,
                    as_type="chain",
                    input={"brief_id": brief_id, "topic": topic},
                )
            )
            yield _LangfuseRun(self._langfuse, root, stack)
