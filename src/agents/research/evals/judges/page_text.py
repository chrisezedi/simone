"""The page text Simone read for each source of a run, for the M2 eval.

Pages are never re-downloaded (they may have changed since). New runs saved them in Postgres
(``source_pages``). Older runs, such as run 4, only have them inside the input of each ``extract``
generation in Langfuse, where the page sits in a ``<source id="S1" ...>`` block.
"""

import re
from collections.abc import Callable

from pydantic import JsonValue, TypeAdapter, ValidationError

from agents.research.evals.langfuse_read import Step

EXTRACT_STEP = "extract"
_SOURCE_BLOCK = re.compile(r'<source id="([^"]+)"[^>]*>\n(.*?)\n</source>', re.S)
_ESCAPED_CLOSE = re.compile(r"<\\/(\s*source)", re.IGNORECASE)  # undoes untrusted.source_block


_JSON: TypeAdapter[JsonValue] = TypeAdapter(JsonValue)


def _user_texts(message_list: JsonValue) -> list[str]:
    if isinstance(message_list, str):  # Langfuse may hand the input back as a JSON string
        try:
            message_list = _JSON.validate_json(message_list)
        except ValidationError:
            return []
    if not isinstance(message_list, list):
        return []
    texts: list[str] = []
    for message in message_list:
        if isinstance(message, dict) and message.get("role") == "user":
            content = message.get("content")
            if isinstance(content, str):
                texts.append(content)
    return texts


def pages_from_extract_inputs(steps: list[Step]) -> dict[str, str]:
    """Source id -> page text, read from the run's ``extract`` generation inputs."""
    pages: dict[str, str] = {}
    for step in steps:
        if step.name != EXTRACT_STEP:
            continue
        for text in _user_texts(step.input):
            for source_id, body in _SOURCE_BLOCK.findall(text):
                pages[source_id] = _ESCAPED_CLOSE.sub(r"</\1", body)
    return pages


def page_texts(steps: list[Step], saved: Callable[[], dict[str, str]]) -> dict[str, str]:
    """The run's pages: the saved copy when there is one, else the copy in Langfuse."""
    return saved() or pages_from_extract_inputs(steps)
