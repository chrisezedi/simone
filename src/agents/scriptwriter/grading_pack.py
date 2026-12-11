"""The grading page: a standalone page Gemini reads to grade a run's scripts on one rubric.

Where it sits in the flow: scriptwriter run → ``run_scripts.read_run_scripts`` → **this page**
→ the owner hands it to Gemini → Gemini's JSON answer → ``scripts.save_scriptwriter_grades``.

Each rubric the page can be built for is one ``GradingRubric`` (see ``GRADING_RUBRICS``): its
name, its page heading, the exact answer shape, the task's rules and its rubric section. The
rubric text is copied here because the rubric document isn't committed. Today there are two:
``ending_pays_off_hook`` (``ENDING_GRADING_RUBRIC``) and ``easy_to_understand``
(``EASY_TO_UNDERSTAND_GRADING_RUBRIC``).

The page holds, in order:
1. the task: grade every script on the chosen rubric only, and answer with one JSON block of
   exactly that rubric's answer shape;
2. the rubric;
3. each script that can be graded: its number, its topic, and every frame's scene, voiceover
   and on-screen text, in order;
4. the scripts left out (failed, or with no trace to put a grade on), with why.

Only what the viewer gets is shown (ADR 0031). The brief, the fact tags, the frame titles and
the planning fields (hook options, answer, closing line, narration, message, arc) stay out:
a frame title such as "Payoff" or the closing line would tell Gemini where the ending starts,
which the rubric asks it to decide itself.

The script numbers are the review page's numbers, kept even when a failed script leaves a gap,
so "script 3" is the same script on the review page, in the queue and in Gemini's answer.
"""

import html
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from agents.scriptwriter.review_page_data import SavedScript, ScriptwriterRunDetails
from agents.scriptwriter.run_scripts import NumberedScript

# --- what differs between rubrics -----------------------------------------------------------------


@dataclass(frozen=True)
class GradingRubric:
    """Everything that differs between one rubric's grading page and another's."""

    rubric_name: str
    page_heading: str
    # The part of the page's file name naming the rubric, e.g. "ending".
    file_name_part: str
    answer_shape: str
    task_rules: tuple[str, ...]
    render_rubric_section: Callable[[], str]


# --- the ending rubric (docs/rubrics/2026-12-01-scriptwriter-rubric.md, section 3) ----------------

ENDING_RUBRIC_NAME = "ending_pays_off_hook"

# The answer Gemini must give, exactly as the save command reads it.
ENDING_ANSWER_SHAPE = (
    '[{"script": 1, "topic": "...", "grade": "pass" | "fail", '
    '"ending_starts_at": "...", "reason": "..."}]'
)

ENDING_RUBRIC_WHAT_IS_JUDGED = (
    "The ending, read next to the hook. Read the whole script and decide yourself where the "
    "ending starts (the payoff is often two or three sentences, such as a question to the "
    "viewer and then the answer). Always quote the words where you think the ending starts, "
    "so a disagreement shows whether it was about the ending or about where it began."
)

# Each condition: its name, then what it means. A script passes only if all three hold.
ENDING_RUBRIC_CONDITIONS: tuple[tuple[str, str], ...] = (
    (
        "It pays off the hook.",
        "It answers or comes back to what the hook raised, so the viewer feels they got "
        "their answer.",
    ),
    (
        "It's clear on its own.",
        "A plain sentence a viewer understands at once, not a muddled or compressed line.",
    ),
    (
        "It feels finished.",
        "It doesn't open a new topic or leave a loose end. A question or call to action for "
        "the viewer is fine if it comes after the payoff.",
    ),
)

ENDING_RUBRIC_FAIL_RULE = "Fail if any one of them doesn't hold."

# Each example: the ending, its grade, and why.
ENDING_RUBRIC_EXAMPLES: tuple[tuple[str, str, str], ...] = (
    (
        'Marathon v3: "One runner rode, the winner was carried, and only fourteen finished."',
        "Pass",
        "Comes back to the hitched ride and ties up the strangeness",
    ),
    (
        'Brain v3: "Your whole brain is in use, just not always at full speed."',
        "Pass",
        "A clear answer to the 10% question",
    ),
    (
        "Brain v2: \"It's not just one tenth of your brain that's still at work.\"",
        "Fail, condition 2",
        "Muddled: it seems to say the opposite of the point",
    ),
    (
        'Robots v2: "...to see whether the robot can fill that tray dependably."',
        "Fail, condition 1",
        "Flat, with no payoff to the hook",
    ),
)

# --- the task -------------------------------------------------------------------------------------

ENDING_TASK_RULES: tuple[str, ...] = (
    "Give one entry per script shown. Use the numbers shown: they can skip a number, because "
    "scripts that failed are left out.",
    "For each script, copy its topic exactly as it is shown.",
    'grade is "pass" or "fail".',
    "ending_starts_at always quotes the words where you think the ending starts.",
    "reason is required on a fail: it names the condition that failed and quotes the words "
    'that caused it, for example: Fails condition 2: "..." is muddled. '
    "On a pass, reason may be empty.",
)

# --- the easy_to_understand rubric (docs/rubrics/2026-12-01-scriptwriter-rubric.md, section 1) ---

EASY_TO_UNDERSTAND_RUBRIC_NAME = "easy_to_understand"

# The answer Gemini must give, exactly as the save command reads it (no ending_starts_at).
EASY_TO_UNDERSTAND_ANSWER_SHAPE = (
    '[{"script": 1, "topic": "...", "grade": "pass" | "fail", "reason": "..."}]'
)

EASY_TO_UNDERSTAND_QUESTION = (
    "Could an average person with no background in the topic, watching once on a phone, get "
    "the main point?"
)

EASY_TO_UNDERSTAND_MAIN_POINT_TEST = (
    "After one watch, could the viewer say the answer to the topic's question in their own "
    'words? For "Do we really use only 10% of our brains?", they should be able to say '
    'something like "No, we use all of it, just not all at full speed." If they would come '
    "away unsure what the answer was, the script fails."
)

EASY_TO_UNDERSTAND_UNCOMMON_WORDS = (
    "An uncommon word is one the average person wouldn't know: a technical term, a short form "
    "or an unusual name. Familiar names such as NASA, Google or Wi-Fi are not uncommon. A word "
    'the script explains ("UPC, the barcode at the checkout") does not count.'
)

# Fail if either holds.
EASY_TO_UNDERSTAND_FAIL_CONDITIONS: tuple[str, ...] = (
    "the script has 3 or more unexplained uncommon words, or",
    "the script fails the main point test, even with no uncommon words.",
)

EASY_TO_UNDERSTAND_PASS_RULE = (
    "Pass otherwise. One or two unexplained uncommon words can still pass."
)

EASY_TO_UNDERSTAND_TASK_RULES: tuple[str, ...] = (
    ENDING_TASK_RULES[0],
    ENDING_TASK_RULES[1],
    ENDING_TASK_RULES[2],
    "reason is required on a fail: it names the condition that failed and quotes the words "
    "that caused it. For the uncommon words condition, list each unexplained uncommon word in "
    'quotes, for example: Fails the uncommon words condition: "ENSO", "SST", '
    '"teleconnection" are not explained. For the main point test, quote the words that leave '
    "the answer unclear. On a pass, reason may be empty.",
)

# Said for a script left out with no problem recorded.
NO_SCRIPT_PROBLEM = "no script was saved"

GRADING_PACK_CSS = """
body { font-family: system-ui, sans-serif; line-height: 1.5; margin: 0; background: #fff;
  color: #1a1a1a; }
main { max-width: 52rem; margin: 0 auto; padding: 1rem; }
pre { background: #f4f4f4; padding: 0.75rem; overflow-x: auto; white-space: pre-wrap; }
table { border-collapse: collapse; width: 100%; }
th, td { border: 1px solid #ccc; padding: 0.4rem; text-align: left; vertical-align: top; }
section.script { border-top: 2px solid #333; margin-top: 2rem; }
dl.frame { margin: 0.75rem 0; }
dl.frame dt { font-weight: 600; }
dl.frame dd { margin: 0 0 0.25rem 1rem; }
"""


def escape(text: str) -> str:
    """Make text safe to put in the page, as the review page does."""
    return html.escape(text, quote=True)


def render_ending_grading_pack(
    run_details: ScriptwriterRunDetails, numbered_scripts: Sequence[NumberedScript]
) -> str:
    """The whole ending grading page, as one standalone HTML file."""
    return render_grading_pack(ENDING_GRADING_RUBRIC, run_details, numbered_scripts)


def render_grading_pack(
    grading_rubric: GradingRubric,
    run_details: ScriptwriterRunDetails,
    numbered_scripts: Sequence[NumberedScript],
) -> str:
    """The whole grading page for one rubric, as one standalone HTML file."""
    page_title = escape(f"{grading_rubric.page_heading}: {run_details.run_name}")
    gradable_scripts = [script for script in numbered_scripts if script.can_be_graded]
    left_out_scripts = [script for script in numbered_scripts if not script.can_be_graded]
    page_parts = [
        f"<h1>{page_title}</h1>",
        render_task(grading_rubric),
        grading_rubric.render_rubric_section(),
        "<h2>The scripts</h2>",
    ]
    for gradable_script in gradable_scripts:
        if gradable_script.saved_script is not None:
            page_parts.append(render_script(gradable_script, gradable_script.saved_script))
    if left_out_scripts:
        page_parts.append(render_left_out_scripts(left_out_scripts))
    page_body = "\n".join(page_parts)
    return "\n".join(
        [
            "<!doctype html>",
            '<html lang="en">',
            "<head>",
            '<meta charset="utf-8">',
            '<meta name="viewport" content="width=device-width, initial-scale=1">',
            f"<title>{page_title}</title>",
            f"<style>{GRADING_PACK_CSS}</style>",
            "</head>",
            f"<body>\n<main>\n{page_body}\n</main>\n</body>",
            "</html>",
            "",
        ]
    )


def task_instructions_for(rubric_name: str) -> tuple[str, ...]:
    """The task's opening lines, the same for every rubric but its name."""
    return (
        f"Grade every script below on {rubric_name} only, using the rubric below. "
        "Grade nothing else.",
        "Answer with one JSON block, and nothing else, in exactly this shape:",
    )


def render_task(grading_rubric: GradingRubric) -> str:
    """What Gemini is asked to do, and the exact shape of its answer."""
    task_parts = ["<h2>The task</h2>"]
    for instruction in task_instructions_for(grading_rubric.rubric_name):
        task_parts.append(f"<p>{escape(instruction)}</p>")
    task_parts.append(f"<pre>{escape(grading_rubric.answer_shape)}</pre>")
    rule_items = "\n".join(f"<li>{escape(rule)}</li>" for rule in grading_rubric.task_rules)
    task_parts.append(f"<ul>\n{rule_items}\n</ul>")
    task_html = "\n".join(task_parts)
    return f"<section>\n{task_html}\n</section>"


def render_ending_rubric() -> str:
    """The ending rubric: what is judged, the three conditions, and the examples table."""
    condition_items = "\n".join(
        f"<li><strong>{escape(condition_name)}</strong> {escape(condition_text)}</li>"
        for condition_name, condition_text in ENDING_RUBRIC_CONDITIONS
    )
    example_rows = "\n".join(
        f"<tr><td>{escape(ending)}</td><td>{escape(grade)}</td><td>{escape(why)}</td></tr>"
        for ending, grade, why in ENDING_RUBRIC_EXAMPLES
    )
    rubric_parts = [
        f"<h2>The rubric: {escape(ENDING_RUBRIC_NAME)}</h2>",
        f"<p><strong>What is judged:</strong> {escape(ENDING_RUBRIC_WHAT_IS_JUDGED)}</p>",
        "<p><strong>Pass</strong> only if all three hold:</p>",
        f"<ol>\n{condition_items}\n</ol>",
        f"<p>{escape(ENDING_RUBRIC_FAIL_RULE)}</p>",
        "<table>",
        "<tr><th>Ending</th><th>Grade</th><th>Why</th></tr>",
        example_rows,
        "</table>",
    ]
    rubric_html = "\n".join(rubric_parts)
    return f"<section>\n{rubric_html}\n</section>"


def render_easy_to_understand_rubric() -> str:
    """The easy_to_understand rubric: the question, the main point test, what an uncommon word
    is, and when a script fails or passes."""
    fail_condition_items = "\n".join(
        f"<li>{escape(fail_condition)}</li>"
        for fail_condition in EASY_TO_UNDERSTAND_FAIL_CONDITIONS
    )
    rubric_parts = [
        f"<h2>The rubric: {escape(EASY_TO_UNDERSTAND_RUBRIC_NAME)}</h2>",
        f"<p><strong>The question:</strong> {escape(EASY_TO_UNDERSTAND_QUESTION)}</p>",
        "<p><strong>The main point test.</strong> "
        f"{escape(EASY_TO_UNDERSTAND_MAIN_POINT_TEST)}</p>",
        f"<p><strong>Uncommon words.</strong> {escape(EASY_TO_UNDERSTAND_UNCOMMON_WORDS)}</p>",
        "<p><strong>Fail</strong> if either:</p>",
        f"<ul>\n{fail_condition_items}\n</ul>",
        f"<p>{escape(EASY_TO_UNDERSTAND_PASS_RULE)}</p>",
    ]
    rubric_html = "\n".join(rubric_parts)
    return f"<section>\n{rubric_html}\n</section>"


# --- the rubrics a page can be built for ----------------------------------------------------------


ENDING_GRADING_RUBRIC = GradingRubric(
    rubric_name=ENDING_RUBRIC_NAME,
    page_heading="Ending grading",
    file_name_part="ending",
    answer_shape=ENDING_ANSWER_SHAPE,
    task_rules=ENDING_TASK_RULES,
    render_rubric_section=render_ending_rubric,
)

EASY_TO_UNDERSTAND_GRADING_RUBRIC = GradingRubric(
    rubric_name=EASY_TO_UNDERSTAND_RUBRIC_NAME,
    page_heading="Easy-to-understand grading",
    file_name_part="easy-to-understand",
    answer_shape=EASY_TO_UNDERSTAND_ANSWER_SHAPE,
    task_rules=EASY_TO_UNDERSTAND_TASK_RULES,
    render_rubric_section=render_easy_to_understand_rubric,
)

# By rubric name, as --rubric takes it.
GRADING_RUBRICS: dict[str, GradingRubric] = {
    grading_rubric.rubric_name: grading_rubric
    for grading_rubric in (ENDING_GRADING_RUBRIC, EASY_TO_UNDERSTAND_GRADING_RUBRIC)
}


def render_script(numbered_script: NumberedScript, saved_script: SavedScript) -> str:
    """One script: its number, its topic, and every frame's scene, voiceover and on-screen
    text, in order. Nothing else of the saved script is shown."""
    script_parts = [
        f"<h3>Script {numbered_script.number}</h3>",
        f"<p><strong>Topic:</strong> {escape(numbered_script.topic)}</p>",
    ]
    for frame_number, frame in enumerate(saved_script.frames, start=1):
        script_parts.extend(
            [
                f"<h4>Frame {frame_number}</h4>",
                '<dl class="frame">',
                f"<dt>Scene</dt><dd>{escape(frame.scene)}</dd>",
                f"<dt>Voiceover</dt><dd>{escape(frame.voiceover)}</dd>",
                f"<dt>On-screen text</dt><dd>{escape(frame.on_screen_text)}</dd>",
                "</dl>",
            ]
        )
    script_html = "\n".join(script_parts)
    return f'<section class="script">\n{script_html}\n</section>'


def render_left_out_scripts(left_out_scripts: Sequence[NumberedScript]) -> str:
    """The scripts not on the page, so the owner knows why they have no grade."""
    left_out_items = "\n".join(
        "<li>"
        + escape(
            f"Not included: script {script.number}, {script.topic}, "
            f"{script.problem or NO_SCRIPT_PROBLEM}"
        )
        + "</li>"
        for script in left_out_scripts
    )
    return (
        "<section>\n<h2>Not included (do not grade these)</h2>\n"
        f"<ul>\n{left_out_items}\n</ul>\n</section>"
    )
