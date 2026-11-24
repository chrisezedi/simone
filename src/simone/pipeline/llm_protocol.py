"""The slice of LLMClient the pipeline stages depend on, so tests can pass a fake."""

from typing import Protocol

from pydantic import BaseModel

from simone.llm.errors import StepName


class StructuredLLM(Protocol):
    def structured[T: BaseModel](
        self, step: StepName, *, system: str, user: str, schema: type[T]
    ) -> T: ...
