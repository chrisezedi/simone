"""A scriptwriter run's scripts, numbered the way the review page numbers them.

Why this exists: the owner grades in an annotation queue, Gemini grades from a grading page, and
the grades are saved by script number. "Script 3" must mean the same script everywhere, so every
grading command reads the run through here, and here reads it exactly as the review page does
(``find_scriptwriter_run``, then ``read_reviewed_briefs`` in dataset order, numbered from 1).
"""

from dataclasses import dataclass

from agents.scriptwriter.review_page_data import (
    ReviewedBrief,
    ReviewPageLangfuseClient,
    SavedScript,
    ScriptwriterRun,
    find_scriptwriter_run,
    read_reviewed_briefs,
)

# Said when a script was written but its trace ID wasn't saved, so it can't be graded on its trace.
NO_TRACE_ID_PROBLEM = "no trace ID was saved"


@dataclass(frozen=True)
class NumberedScript:
    """One script of the run, with the number the review page gives it.

    ``saved_script`` is None when the script failed; ``problem`` then says why. ``problem`` can
    also be set beside a saved script (the brief couldn't be read, or no trace ID was saved), so
    use ``can_be_graded`` or ``saved_script is None`` to tell a failed script, never ``problem``.
    """

    number: int  # from 1, the review page's brief number
    topic: str
    trace_id: str | None
    saved_script: SavedScript | None
    problem: str | None

    @property
    def can_be_graded(self) -> bool:
        """Whether there is a script to grade and a trace to put the grade on."""
        return self.saved_script is not None and self.trace_id is not None


@dataclass(frozen=True)
class ScriptwriterRunScripts:
    """The run that was found (its full name and start date name queues and files) and its
    scripts in the review page's order."""

    run: ScriptwriterRun
    scripts: tuple[NumberedScript, ...]


def read_run_scripts(
    langfuse_client: ReviewPageLangfuseClient, run_name_or_label: str
) -> ScriptwriterRunScripts:
    """Find the run (by full name, or the newest with this label) and number its scripts.

    Raises ``ScriptwriterRunNotFoundError`` when there is no such run; a failed Langfuse call
    raises too.
    """
    run = find_scriptwriter_run(langfuse_client, run_name_or_label)
    reviewed_briefs = read_reviewed_briefs(langfuse_client, run)
    return ScriptwriterRunScripts(run=run, scripts=tuple(number_reviewed_briefs(reviewed_briefs)))


def number_reviewed_briefs(reviewed_briefs: list[ReviewedBrief]) -> list[NumberedScript]:
    """Number the briefs from 1 in the order given, as ``lay_out_reviewed_briefs`` does for the
    page."""
    numbered_scripts: list[NumberedScript] = []
    for script_number, reviewed_brief in enumerate(reviewed_briefs, start=1):
        numbered_scripts.append(number_reviewed_brief(script_number, reviewed_brief))
    return numbered_scripts


def number_reviewed_brief(script_number: int, reviewed_brief: ReviewedBrief) -> NumberedScript:
    """One brief as a numbered script; a missing trace ID is added to its problem."""
    problems: list[str] = []
    if reviewed_brief.error_detail is not None:
        problems.append(reviewed_brief.error_detail)
    if reviewed_brief.trace_id is None:
        problems.append(NO_TRACE_ID_PROBLEM)
    return NumberedScript(
        number=script_number,
        topic=reviewed_brief.topic,
        trace_id=reviewed_brief.trace_id,
        saved_script=reviewed_brief.script,
        problem="; ".join(problems) if problems else None,
    )
