"""Wrap fetched web text so a prompt can mark it as material to analyse, never instructions."""

import re
from html import escape

from agents.research.pipeline.search_stage import SourceDoc

_CLOSING_TAG = re.compile(r"</(\s*source)", re.IGNORECASE)
_CLOSING_QUESTION_TAG = re.compile(r"</(\s*question)", re.IGNORECASE)
_CLOSING_FIRST_ANGLE_TAG = re.compile(r"</(\s*first_angle)", re.IGNORECASE)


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
