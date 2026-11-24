"""Wrap fetched web text so a prompt can mark it as material to analyse, never instructions."""

import re
from html import escape

from simone.pipeline.search_stage import SourceDoc

_CLOSING_TAG = re.compile(r"</(\s*source)", re.IGNORECASE)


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
