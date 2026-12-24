"""Wrap fetched web text so a prompt can mark it as material to analyse, never instructions."""

import re
from collections.abc import Sequence
from html import escape

from agents.research.pipeline.search_stage import SourceDoc

_CLOSING_TAG = re.compile(r"</(\s*source)", re.IGNORECASE)
_CLOSING_QUESTION_TAG = re.compile(r"</(\s*question)", re.IGNORECASE)
_CLOSING_FIRST_ANGLE_TAG = re.compile(r"</(\s*first_angle)", re.IGNORECASE)
_CLOSING_MAIN_ANSWER_TAG = re.compile(r"</(\s*main_answer)", re.IGNORECASE)
# Also matches the start of a closing ``facts`` tag, so one rewrite covers both blocks.
_CLOSING_FACT_TAG = re.compile(r"</(\s*fact)", re.IGNORECASE)
# Every tag a refused answer is wrapped in; ``refused_answer`` also covers ``refused_answers``.
_CLOSING_REFUSED_ANSWER_TAG = re.compile(
    r"</(\s*(?:refused_answer|main_answer|reason))", re.IGNORECASE
)


def source_block(source: SourceDoc) -> str:
    """``<source id=".." title=".." publisher="..">`` text ``</source>``.

    Any literal closing ``source`` tag in the page text is rewritten to ``<\\/source`` so a
    page cannot end the block early. Attribute values are HTML-escaped.
    """
    text = _CLOSING_TAG.sub(r"<\\/\1", source.text)
    return (
        f'<source id="{escape(source.id)}" title="{escape(source.title)}" '
        f'publisher="{escape(source.publisher)}">\n{text}\n</source>'
    )


def question_block(question: str) -> str:
    """``<question>`` text ``</question>``. Simone's own question was chosen from web pages, so a
    literal closing ``question`` tag in it is rewritten to ``<\\/question`` and cannot end the
    block early."""
    neutralised = _CLOSING_QUESTION_TAG.sub(r"<\\/\1", question)
    return f"<question>{neutralised}</question>"


def first_angle_block(question: str, failure: str) -> str:
    """``<first_angle>`` with the first question (in a ``question_block``) and why it came up
    short, for choosing a second angle. The question was chosen from web pages, so it can close
    neither its own block nor this one; the failure words come from code."""
    neutralised = _CLOSING_FIRST_ANGLE_TAG.sub(r"<\\/\1", question)
    return (
        f"<first_angle>\n{question_block(neutralised)}\n<failure>{failure}</failure>\n"
        "</first_angle>"
    )


def main_answer_block(main_answer_sentence: str, cites: Sequence[str] = ()) -> str:
    """``<main_answer>`` text ``</main_answer>``, with the ids of the facts it rests on as
    ``cites=".."`` when given. The sentence was written by a model from web facts, so a literal
    closing ``main_answer`` tag in it is rewritten to ``<\\/main_answer`` and cannot end the block
    early."""
    neutralised = _CLOSING_MAIN_ANSWER_TAG.sub(r"<\\/\1", main_answer_sentence)
    cites_attribute = f' cites="{escape(", ".join(cites))}"' if cites else ""
    return f"<main_answer{cites_attribute}>{neutralised}</main_answer>"


def fact_element(fact_id: str, source_id: str, publisher: str, text: str) -> str:
    """``<fact id=".." source_id=".." publisher="..">`` text ``</fact>``. The text came from a web
    page, so a literal closing ``fact`` or ``facts`` tag in it is rewritten to ``<\\/fact`` and
    cannot end the element or the block early. Attribute values are HTML-escaped."""
    neutralised = _CLOSING_FACT_TAG.sub(r"<\\/\1", text)
    return (
        f'<fact id="{escape(fact_id)}" source_id="{escape(source_id)}" '
        f'publisher="{escape(publisher)}">{neutralised}</fact>'
    )


def facts_block(fact_elements: Sequence[str]) -> str:
    """``<facts>`` with one ``fact_element`` per line, ``</facts>``."""
    return "<facts>\n" + "\n".join(fact_elements) + "\n</facts>"


def refused_answer_element(
    main_answer_sentence: str, cites: Sequence[str], reasons: Sequence[str]
) -> str:
    """``<refused_answer>`` with the sentence, the ids of the facts it rested on, and one
    ``<reason>`` for each thing wrong with it. A reason can quote a judge, who read web pages, so
    it is fenced like the sentence: neither can close its own tag or the ones around it."""

    def neutralised(text: str) -> str:
        return _CLOSING_REFUSED_ANSWER_TAG.sub(r"<\\/\1", text)

    reason_lines = "\n".join(f"<reason>{neutralised(reason)}</reason>" for reason in reasons)
    return (
        f"<refused_answer>\n{main_answer_block(neutralised(main_answer_sentence), cites)}\n"
        f"{reason_lines}\n</refused_answer>"
    )


def refused_answers_block(refused_answer_elements: Sequence[str]) -> str:
    """``<refused_answers>`` with one ``refused_answer_element`` after another."""
    return "<refused_answers>\n" + "\n".join(refused_answer_elements) + "\n</refused_answers>"
