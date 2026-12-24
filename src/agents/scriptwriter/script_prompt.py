"""Build the instructions one script is written with: shared rules plus one way to tell the story.

Where it sits in the flow: brief → **its instructions** → script → storyboard markdown → Langfuse.

The scriptwriter has three prompt files in ``prompts/scriptwriter/``:
- ``script_rules``: the rules every script follows, with a named gap such as ``[[STORYTELLING]]``
  wherever the two kinds of video differ;
- ``why_story``: what fills the gaps for a "why" story, and for every video that isn't clearly
  a "How X works" one;
- ``how_it_works_story``: what fills the same gaps for a "How X works" video.

A story file holds one part per gap, each under a heading such as ``=== STORYTELLING ===``. The
model only ever sees the joined text, so it never reads the other kind's storytelling.
"""

import re
from dataclasses import dataclass
from typing import Protocol

from pydantic import BaseModel, ValidationError

from agents.scriptwriter.brief_to_model_input import UnvalidatedBrief, parse_unvalidated_brief
from core.prompt_store import FetchedPrompt

SCRIPT_RULES_PROMPT_NAME = "scriptwriter/script_rules"
WHY_STORY_PROMPT_NAME = "scriptwriter/why_story"
HOW_IT_WORKS_STORY_PROMPT_NAME = "scriptwriter/how_it_works_story"

# A gap in the rules, e.g. "[[ANSWER RULE]]", and the heading of the story part that fills it.
GAP_IN_RULES = re.compile(r"\[\[([A-Z ]+)\]\]")
STORY_PART_HEADING = re.compile(r"^=== ([A-Z ]+) ===\n", re.MULTILINE)

# "How solar panels work", "How does a fridge work?", "How do vaccines work in the body?".
# Not "How many people work…" or "How did … work": those ask for a number or a piece of history.
HOW_IT_WORKS_QUESTION = re.compile(
    r"^\s*how\s+(?!(?:many|much|long|often|far|fast|old|big|hard|well|did|to)\b).+\bworks?\b",
    re.IGNORECASE,
)


class ScriptPromptPartsError(ValueError):
    """The rules and a story file don't fit together: a gap has no part, or a part no gap."""


class ProductionPromptSource(Protocol):
    """Fetches the ``production`` version of a prompt (``LangfusePromptSource`` does)."""

    def get(self, name: str) -> FetchedPrompt: ...


@dataclass(frozen=True)
class ScriptPromptParts:
    """The scriptwriter's three prompt files, as fetched."""

    rules: FetchedPrompt
    why_story: FetchedPrompt
    how_it_works_story: FetchedPrompt

    def describe_versions(self) -> str:
        """Every file with its version, for the record of a run that writes many scripts."""
        prompts = (self.rules, self.why_story, self.how_it_works_story)
        return ", ".join(f"{prompt.name} v{prompt.version}" for prompt in prompts)


def fetch_script_prompt_parts(prompt_source: ProductionPromptSource) -> ScriptPromptParts:
    """Fetch the three files. Lets ``PromptUnavailableError`` through when one can't be read."""
    return ScriptPromptParts(
        rules=prompt_source.get(SCRIPT_RULES_PROMPT_NAME),
        why_story=prompt_source.get(WHY_STORY_PROMPT_NAME),
        how_it_works_story=prompt_source.get(HOW_IT_WORKS_STORY_PROMPT_NAME),
    )


def build_script_prompt(
    unvalidated_brief: UnvalidatedBrief, prompt_parts: ScriptPromptParts
) -> FetchedPrompt:
    """The full instructions for one brief: the rules, with the story that fits its question.

    Its name and version together say which version of both files was used, for example
    "scriptwriter/script_rules v2 + scriptwriter/why_story" and version 5.
    """
    rules = prompt_parts.rules
    story = prompt_parts.why_story
    if does_question_ask_how_something_works(read_question_the_video_answers(unvalidated_brief)):
        story = prompt_parts.how_it_works_story
    return FetchedPrompt(
        name=f"{rules.name} v{rules.version} + {story.name}",
        version=story.version,
        text=fill_gaps_in_rules(rules.text, story.text),
    )


def does_question_ask_how_something_works(question: str) -> bool:
    """Whether the question has the form "How X works" or "How does X work?"."""
    return HOW_IT_WORKS_QUESTION.match(question) is not None


class BriefQuestion(BaseModel):
    """Only what a brief's video is about, read leniently so an older brief can be read too."""

    topic: str
    angle_question: str | None = None


def read_question_the_video_answers(unvalidated_brief: UnvalidatedBrief) -> str:
    """The brief's question, or its topic when it has none.

    A brief that can't be read gives "": writing its script fails later with a clear reason.
    """
    try:
        brief = parse_unvalidated_brief(unvalidated_brief, BriefQuestion)
    except ValidationError:
        return ""
    if brief.angle_question is None or not brief.angle_question.strip():
        return brief.topic
    return brief.angle_question


def fill_gaps_in_rules(rules_text: str, story_text: str) -> str:
    """Put each part of the story file into the gap with its name.

    Raises ``ScriptPromptPartsError`` unless the gaps and the parts have the same names.
    """
    story_parts = split_story_into_parts(story_text)
    gap_names = set(GAP_IN_RULES.findall(rules_text))
    if gap_names != set(story_parts):
        raise ScriptPromptPartsError(
            f"the rules have the gaps {sorted(gap_names)}, "
            f"but the story has the parts {sorted(story_parts)}"
        )
    return GAP_IN_RULES.sub(lambda gap: story_parts[gap.group(1)], rules_text)


def split_story_into_parts(story_text: str) -> dict[str, str]:
    """Each part of a story file by its name, without the line break that ends it."""
    headings = list(STORY_PART_HEADING.finditer(story_text))
    story_parts: dict[str, str] = {}
    for position, heading in enumerate(headings):
        is_last_part = position == len(headings) - 1
        part_end = len(story_text) if is_last_part else headings[position + 1].start()
        story_parts[heading.group(1)] = story_text[heading.end() : part_end].removesuffix("\n")
    return story_parts
