"""The number check on a written draft: every number in it must also appear in the material the
model was given.

The material is the script, topic, question, and each fact's text, quotes and caveats (see
``post_draft_input.list_texts_numbers_may_come_from``). Thousands commas and trailing decimal
zeros are ignored ("1,000" is "1000", "2.50" is "2.5"), a number glued to a unit, "%" or "$" is
still found, and "the 1960s" counts as 1960. Spelled-out numbers are not checked: the prompt asks
for digits.
"""

import re
from collections.abc import Sequence

# A number with thousands commas (1,000), or a plain one (1000), each maybe with decimals.
NUMBER = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?(?!\d)|\d+(?:\.\d+)?")


def _same_number_key(number_as_written: str) -> str:
    """ "1,000" -> "1000", "2.50" -> "2.5", "3.0" -> "3": what makes two spellings one number."""
    without_commas = number_as_written.replace(",", "")
    if "." not in without_commas:
        return without_commas
    return without_commas.rstrip("0").rstrip(".")


def _numbers_in(text: str) -> list[str]:
    """Every number in the text, as written."""
    return NUMBER.findall(text)


def find_numbers_missing_from_material(draft_text: str, material_texts: Sequence[str]) -> list[str]:
    """The draft's numbers (as written, each once, in order) that no material text contains."""
    numbers_in_material = {
        _same_number_key(number) for text in material_texts for number in _numbers_in(text)
    }
    missing_by_key: dict[str, str] = {}
    for number in _numbers_in(draft_text):
        key = _same_number_key(number)
        if key not in numbers_in_material:
            missing_by_key.setdefault(key, number)
    return list(missing_by_key.values())


def keep_numbers_still_in_text(listed_numbers: Sequence[str], text: str) -> list[str]:
    """The listed numbers (in their order) that are still a whole number in the text. A number
    edited out of the title and description is dropped, and "25" is not found inside "1250"."""
    keys_in_text = {_same_number_key(number) for number in _numbers_in(text)}
    return [number for number in listed_numbers if _same_number_key(number) in keys_in_text]
