"""A run's facts and pages, and the questions and answer they are used with, shared by
the main answer tests."""

from datetime import date

from agents.research.pipeline.angle import AngleQuestion
from agents.research.pipeline.extract import IdentifiedCandidate
from agents.research.pipeline.main_answer import MainAnswer
from agents.research.pipeline.search_stage import SourceDoc

TOPIC = "pyramids"
SIMONE_QUESTION = AngleQuestion("Why did so many peoples build pyramids?", "simone")
OWNER_QUESTION = AngleQuestion("why pyramids", "owner")
SENTENCE = "Pyramids were built as man-made mountains joining earth and sky."


def quote_of(n: int) -> str:
    return f"The page says thing number {n} plainly and at length."


def candidate(n: int, source_id: str) -> IdentifiedCandidate:
    return IdentifiedCandidate(
        id=f"C{n}",
        source_id=source_id,
        text=f"fact number {n}",
        quote=quote_of(n),
        hedged=False,
    )


FACTS = [candidate(1, "S1"), candidate(2, "S2"), candidate(3, "S1"), candidate(4, "S2")]


def source(n: int) -> SourceDoc:
    quotes = " ".join(c.quote for c in FACTS if c.source_id == f"S{n}")
    return SourceDoc(
        id=f"S{n}",
        title=f"Title {n}",
        url=f"https://publisher{n}.com/page",
        publisher=f"publisher{n}.com",
        author=None,
        published_date=date(2024, 1, 1),
        text=f"Intro. {quotes} Outro.",
    )


SOURCES = [source(1), source(2)]

ANSWER = MainAnswer(SENTENCE, ("C1", "C2"), SIMONE_QUESTION)
