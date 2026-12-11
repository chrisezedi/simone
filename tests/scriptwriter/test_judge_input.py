"""What a scriptwriter judge reads: only what the viewer gets (ADR 0031)."""

from agents.scriptwriter.judge_input import build_judge_input
from agents.scriptwriter.review_page_data import SavedScript
from agents.scriptwriter.script_form import HardWord, ScriptFrame
from agents.scriptwriter.script_judges import ALL_SCRIPT_JUDGE_NAMES

# Marker strings for everything a judge must never see.
PLANNING_HOOK_OPTION = "PLANNING-HOOK-OPTION-TWO"
PLANNING_CHOSEN_HOOK = "PLANNING-CHOSEN-HOOK"
PLANNING_HOOK_CHOICE_REASON = "PLANNING-HOOK-CHOICE-REASON"
PLANNING_ANSWER = "PLANNING-ANSWER"
PLANNING_CLOSING_LINE = "PLANNING-CLOSING-LINE"
PLANNING_HARD_WORD = "PLANNING-HARD-WORD"
PLANNING_HARD_WORD_SAID = "PLANNING-HARD-WORD-SAID"
PLANNING_NARRATION = "PLANNING-NARRATION"
PLANNING_MESSAGE = "PLANNING-MESSAGE"
PLANNING_ARC = "PLANNING-ARC"
FRAME_TITLE = "FRAME-TITLE-PAYOFF"
FACT_TAG = "FACT-TAG-Q7"
FRAME_DURATION_SECONDS = 4.25
TOPIC = "Why do onions make us cry?"

HIDDEN_MARKERS = (
    PLANNING_HOOK_OPTION,
    PLANNING_CHOSEN_HOOK,
    PLANNING_HOOK_CHOICE_REASON,
    PLANNING_ANSWER,
    PLANNING_CLOSING_LINE,
    PLANNING_HARD_WORD,
    PLANNING_HARD_WORD_SAID,
    PLANNING_NARRATION,
    PLANNING_MESSAGE,
    PLANNING_ARC,
    FRAME_TITLE,
    FACT_TAG,
    str(FRAME_DURATION_SECONDS),
)


def make_frame(frame_name: str) -> ScriptFrame:
    return ScriptFrame(
        title=FRAME_TITLE,
        duration_seconds=FRAME_DURATION_SECONDS,
        scene=f"{frame_name} scene",
        voiceover=f"{frame_name} voiceover",
        on_screen_text=f"{frame_name} on-screen text",
        facts=[FACT_TAG],
    )


THREE_FRAMES = [make_frame("first"), make_frame("second"), make_frame("third")]


def version_3_saved_script() -> SavedScript:
    return SavedScript(
        hook_options=["first hook", PLANNING_HOOK_OPTION, "third hook"],
        chosen_hook=PLANNING_CHOSEN_HOOK,
        answer=PLANNING_ANSWER,
        narration=PLANNING_NARRATION,
        hook_choice_reason=PLANNING_HOOK_CHOICE_REASON,
        closing_line=PLANNING_CLOSING_LINE,
        hard_words=[HardWord(word=PLANNING_HARD_WORD, how_it_is_said=PLANNING_HARD_WORD_SAID)],
        message=PLANNING_MESSAGE,
        arc=PLANNING_ARC,
        frames=THREE_FRAMES,
    )


def version_2_saved_script() -> SavedScript:
    """Version 2 had hook options, a chosen hook, an answer and a narration, nothing later."""
    return SavedScript.model_validate(
        {
            "hook_options": ["first hook", PLANNING_HOOK_OPTION, "third hook"],
            "chosen_hook": PLANNING_CHOSEN_HOOK,
            "answer": PLANNING_ANSWER,
            "narration": PLANNING_NARRATION,
            "message": PLANNING_MESSAGE,
            "arc": PLANNING_ARC,
            "frames": [frame.model_dump() for frame in THREE_FRAMES],
        }
    )


def version_1_saved_script() -> SavedScript:
    """Version 1 had only a message, an arc and the frames."""
    return SavedScript.model_validate(
        {
            "message": PLANNING_MESSAGE,
            "arc": PLANNING_ARC,
            "frames": [frame.model_dump() for frame in THREE_FRAMES],
        }
    )


EXPECTED_WHOLE_SCRIPT_INPUT = """<script>
Frame 1
Scene: first scene
Voiceover: first voiceover
On-screen text: first on-screen text

Frame 2
Scene: second scene
Voiceover: second voiceover
On-screen text: second on-screen text

Frame 3
Scene: third scene
Voiceover: third voiceover
On-screen text: third on-screen text
</script>"""

EXPECTED_HOOK_INPUT = """<script>
Frame 1
Scene: first scene
Voiceover: first voiceover
On-screen text: first on-screen text
</script>"""


EXPECTED_EASY_TO_UNDERSTAND_INPUT = f"<topic>\n{TOPIC}\n</topic>\n\n{EXPECTED_WHOLE_SCRIPT_INPUT}"


def test_the_easy_to_understand_judge_reads_the_topic_then_every_frame() -> None:
    judge_input = build_judge_input("easy_to_understand", TOPIC, version_3_saved_script())

    assert judge_input == EXPECTED_EASY_TO_UNDERSTAND_INPUT


def test_the_hook_and_ending_judges_never_see_the_topic() -> None:
    for judge_name in ("hook_grabs_attention", "ending_pays_off_hook"):
        judge_input = build_judge_input(judge_name, TOPIC, version_3_saved_script())
        assert TOPIC not in judge_input, judge_name
        assert "<topic>" not in judge_input, judge_name


def test_the_ending_judge_reads_every_frame_too() -> None:
    judge_input = build_judge_input("ending_pays_off_hook", TOPIC, version_3_saved_script())

    assert judge_input == EXPECTED_WHOLE_SCRIPT_INPUT


def test_the_hook_judge_reads_only_the_first_frame() -> None:
    judge_input = build_judge_input("hook_grabs_attention", TOPIC, version_3_saved_script())

    assert judge_input == EXPECTED_HOOK_INPUT
    assert "second" not in judge_input
    assert "Frame 2" not in judge_input


def test_no_judge_sees_fact_tags_titles_durations_or_planning_fields() -> None:
    for judge_name in ALL_SCRIPT_JUDGE_NAMES:
        judge_input = build_judge_input(judge_name, TOPIC, version_3_saved_script())
        for hidden_marker in HIDDEN_MARKERS:
            assert hidden_marker not in judge_input, (judge_name, hidden_marker)


def test_a_version_2_saved_script_builds_the_same_input() -> None:
    assert (
        build_judge_input("ending_pays_off_hook", TOPIC, version_2_saved_script())
        == EXPECTED_WHOLE_SCRIPT_INPUT
    )
    assert build_judge_input("hook_grabs_attention", TOPIC, version_2_saved_script()) == (
        EXPECTED_HOOK_INPUT
    )


def test_a_version_1_saved_script_builds_the_same_input() -> None:
    assert (
        build_judge_input("ending_pays_off_hook", TOPIC, version_1_saved_script())
        == EXPECTED_WHOLE_SCRIPT_INPUT
    )
    assert build_judge_input("hook_grabs_attention", TOPIC, version_1_saved_script()) == (
        EXPECTED_HOOK_INPUT
    )


def test_an_empty_on_screen_text_still_shows_its_label() -> None:
    frame_with_no_text = ScriptFrame(
        title=FRAME_TITLE,
        duration_seconds=2,
        scene="a dark phone",
        voiceover="Now you know.",
        on_screen_text="",
        facts=[],
    )
    saved_script = SavedScript(message="m", arc="a", frames=[frame_with_no_text])

    judge_input = build_judge_input("hook_grabs_attention", TOPIC, saved_script)

    assert "On-screen text: \n" in judge_input
