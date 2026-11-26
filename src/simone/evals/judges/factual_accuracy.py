"""M3 eval, true: is the fact correct by current best evidence?

One fact at a time (owner decisions, 2026-11-26). The judge sees only the brief's topic and the
fact, never Simone's quotes, sources or tags. Code searches Exa for the fact and hands the judge
the results; nothing is filtered or excluded. The judge (an Anthropic model) answers pass, fail or
unsure with a reason and the sources it relied on. Its instructions live only in Langfuse
(``simone/judge-true``), fetched at the start of each eval run.

Code rule: a pass or fail that names no source becomes unsure.
"""

from dataclasses import dataclass
from html import escape
from typing import Literal, Protocol

from pydantic import BaseModel, Field

from simone.costs import add_cost
from simone.llm.errors import StepName
from simone.pipeline.prompt_store import FetchedPrompt
from simone.search.exa_search import SearchHit, SearchResponse

JUDGE_TRUE_PROMPT = "simone/judge-true"
JUDGE_STEP: StepName = "judge_true"

Verdict = Literal["pass", "fail", "unsure"]


class JudgeSource(BaseModel):
    url: str
    title: str
    line: str = Field(
        description="A short line from the page that confirms or contradicts the fact"
    )


class JudgeAnswer(BaseModel):
    verdict: Verdict
    reason: str = Field(description="One or two plain sentences")
    sources: list[JudgeSource]


class FactSearch(Protocol):
    def search(self, query: str) -> SearchResponse: ...


class JudgeLLM(Protocol):
    def structured[T: BaseModel](
        self, step: StepName, *, system: str, user: str, schema: type[T]
    ) -> T: ...


@dataclass(frozen=True)
class TruthResult:
    claim_id: str
    verdict: Verdict
    reason: str
    sources: list[JudgeSource]
    query: str
    result_urls: list[str]

    def comment(self) -> str:
        lines = [self.reason.strip()]
        lines += [f"- {s.title} ({s.url}): {s.line}" for s in self.sources]
        return "\n".join(lines)


def _results_block(hits: list[SearchHit]) -> str:
    """Search results as untrusted material: each in its own tag, text escaped."""
    parts = []
    for n, hit in enumerate(hits, start=1):
        published = hit.published_date.isoformat() if hit.published_date else "unknown"
        parts.append(
            f'<result n="{n}" title="{escape(hit.title or "")}" url="{escape(hit.url)}" '
            f'published="{published}">\n{escape(hit.text or "")}\n</result>'
        )
    return "<search_results>\n" + "\n".join(parts) + "\n</search_results>"


def user_message(topic: str, fact: str, hits: list[SearchHit]) -> str:
    return f"<topic>{escape(topic)}</topic>\n<fact>{escape(fact)}</fact>\n{_results_block(hits)}"


def judge_fact(
    claim_id: str,
    topic: str,
    fact: str,
    *,
    search: FactSearch,
    llm: JudgeLLM,
    prompt: FetchedPrompt,
) -> TruthResult:
    """Search for the fact, then ask the judge. Raises ``SearchError`` or ``LLMCallError`` when a
    call fails after its retries (the caller records the fact as errored)."""
    found = search.search(fact)
    add_cost("exa", found.cost_dollars)
    hits = [h for h in found.hits if h.text and h.text.strip()]
    answer = llm.structured(
        JUDGE_STEP, system=prompt.text, user=user_message(topic, fact, hits), schema=JudgeAnswer
    )
    verdict: Verdict = answer.verdict
    reason = answer.reason
    if verdict != "unsure" and not answer.sources:
        verdict = "unsure"
        reason = f"{reason} (No sources were named, so this counts as unsure.)"
    return TruthResult(
        claim_id=claim_id,
        verdict=verdict,
        reason=reason,
        sources=answer.sources,
        query=fact,
        result_urls=[h.url for h in hits],
    )
