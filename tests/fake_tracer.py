"""A tracer that records the observation tree, for asserting what a run reports."""

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field

from simone.db.briefs_repo import Origin, TopicType
from simone.tracing import JsonValue, Score, StageKind


@dataclass
class Node:
    name: str
    kind: str
    input: JsonValue
    output: JsonValue = None
    metadata: dict[str, JsonValue] = field(default_factory=dict)
    error: str | None = None
    closed: bool = False
    children: list["Node"] = field(default_factory=list)

    def child(self, name: str) -> "Node":
        [match] = [c for c in self.children if c.name == name]
        return match

    def walk(self) -> Iterator["Node"]:
        yield self
        for child in self.children:
            yield from child.walk()


class RecordingSpan:
    def __init__(self, node: Node, tracer: "RecordingTracer") -> None:
        self.node = node
        self._tracer = tracer

    def set_output(self, output: JsonValue) -> None:
        self.node.output = output

    def set_metadata(self, metadata: Mapping[str, JsonValue]) -> None:
        self.node.metadata.update(metadata)

    def mark_error(self, message: str) -> None:
        self.node.error = message


class RecordingRunSpan(RecordingSpan):
    def __init__(self, node: Node, tracer: "RecordingTracer", trace_id: str | None) -> None:
        super().__init__(node, tracer)
        self._trace_id = trace_id

    @property
    def trace_id(self) -> str | None:
        return self._trace_id

    def set_topic_type(self, topic_type: TopicType) -> None:
        self._tracer.tags.append(f"topic_type:{topic_type}")
        self._tracer.events.append(("topic_type", topic_type))

    def stage(
        self,
        name: str,
        kind: StageKind,
        *,
        input: JsonValue,
        metadata: Mapping[str, JsonValue] | None = None,
    ) -> AbstractContextManager[RecordingSpan]:
        return self._stage(name, kind, input, metadata)

    @contextmanager
    def _stage(
        self, name: str, kind: StageKind, input: JsonValue, metadata: Mapping[str, JsonValue] | None
    ) -> Iterator[RecordingSpan]:
        node = Node(name, kind, input, metadata=dict(metadata or {}))
        self.node.children.append(node)
        self._tracer.events.append(("open", name))
        try:
            yield RecordingSpan(node, self._tracer)
        except BaseException as error:
            node.error = type(error).__name__
            raise
        finally:
            node.closed = True
            self._tracer.events.append(("close", name))


@dataclass
class RecordingTracer:
    trace_id: str | None = "trace-1"
    root: Node | None = None
    tags: list[str] = field(default_factory=list)
    events: list[tuple[str, str]] = field(default_factory=list)
    sent: list[tuple[str, list[Score]]] = field(default_factory=list)
    on_scores: Callable[[], None] | None = None
    run_args: dict[str, str | None] = field(default_factory=dict)

    @contextmanager
    def run(
        self, *, topic: str, origin: Origin | None, brief_id: str
    ) -> Iterator[RecordingRunSpan]:
        self.run_args = {"origin": origin, "brief_id": brief_id}
        if origin is not None:
            self.tags.append(f"origin:{origin}")
        self.root = Node("simone-research-brief", "chain", {"topic": topic})
        self.events.append(("open", "run"))
        try:
            yield RecordingRunSpan(self.root, self, self.trace_id)
        finally:
            self.root.closed = True
            self.events.append(("close", "run"))

    def send_scores(self, trace_id: str, scores: Sequence[Score]) -> None:
        self.events.append(("scores", trace_id))
        if self.on_scores is not None:
            self.on_scores()
        self.sent.append((trace_id, list(scores)))
