"""Tiny versions of the scriptwriter's three prompt files, for tests about loading and joining."""

from agents.scriptwriter.script_prompt import ScriptPromptParts
from core.prompt_store import FetchedPrompt

RULES_TEXT = "You write scripts for reels. [[STORYTELLING]]"
WHY_STORY_TEXT = "=== STORYTELLING ===\nSay why.\n"
HOW_IT_WORKS_STORY_TEXT = "=== STORYTELLING ===\nSay how.\n"

# File name -> text, as in ``prompts/scriptwriter/``.
SCRIPT_PROMPT_FILES = {
    "script_rules.md": RULES_TEXT,
    "why_story.md": WHY_STORY_TEXT,
    "how_it_works_story.md": HOW_IT_WORKS_STORY_TEXT,
}

# Langfuse name -> (version, text), as the fake Langfuse holds its ``production`` prompts.
SCRIPT_PROMPTS_IN_PRODUCTION = {
    "scriptwriter/script_rules": (4, RULES_TEXT),
    "scriptwriter/why_story": (2, WHY_STORY_TEXT),
    "scriptwriter/how_it_works_story": (3, HOW_IT_WORKS_STORY_TEXT),
}

SCRIPT_PROMPT_PARTS = ScriptPromptParts(
    rules=FetchedPrompt("scriptwriter/script_rules", 4, RULES_TEXT),
    why_story=FetchedPrompt("scriptwriter/why_story", 2, WHY_STORY_TEXT),
    how_it_works_story=FetchedPrompt("scriptwriter/how_it_works_story", 3, HOW_IT_WORKS_STORY_TEXT),
)
