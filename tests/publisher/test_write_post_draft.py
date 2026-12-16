"""Writing one post draft: one model call, clean-up, number check, at most one rewrite.

The model is a fake, so these tests make no network calls.
"""

from dataclasses import dataclass, field

import pytest
from pydantic import BaseModel

from agents.publisher.post_draft_form import PostDraftForm
from agents.publisher.write_post_draft import WrittenPostDraft, write_post_draft
from agents.research.pipeline.schemas import GatedBrief, Quote
from agents.scriptwriter.brief_to_model_input import validate_brief
from core.llm.errors import LLMCallError, StepName
from core.prompt_store import FetchedPrompt
from tests.scriptwriter.test_brief_to_model_input import airplane_mode_brief

PROMPT = FetchedPrompt(name="publisher/write_post", version=2, text="You write post text.")
NARRATION = "A short narration with no digits at all."
FAILURE = LLMCallError("write_post", "provider_error", "boom", 502)


def make_brief(*, fact_text: str, quote_text: str = "A quote without digits.") -> GatedBrief:
    """The airplane-mode brief with its first fact and that fact's first quote replaced."""
    brief = validate_brief(airplane_mode_brief())
    first_fact = brief.claims[0]
    quote = Quote(source_id=first_fact.quotes[0].source_id, text=quote_text)
    changed_fact = first_fact.model_copy(update={"text": fact_text, "quotes": [quote]})
    plain_facts = [
        fact.model_copy(update={"text": "A plain fact.", "quotes": [quote.model_copy()]})
        for fact in brief.claims[1:]
    ]
    return brief.model_copy(
        update={
            "topic": "Airplane mode",
            "claims": [changed_fact, *plain_facts],
            "caveats": [],
            "angle_question": None,
        }
    )


@dataclass(frozen=True)
class ModelCall:
    step: StepName
    system_message: str
    user_message: str
    schema_name: str


@dataclass
class ScriptedFakeLLMClient:
    """Answers each call with the next scripted draft, or raises the next scripted failure."""

    replies: list[PostDraftForm | LLMCallError]
    calls: list[ModelCall] = field(default_factory=list)

    def structured[T: BaseModel](
        self, step: StepName, *, system: str, user: str, schema: type[T]
    ) -> T:
        self.calls.append(ModelCall(step, system, user, schema.__name__))
        reply = self.replies[len(self.calls) - 1]
        if isinstance(reply, LLMCallError):
            raise reply
        return schema.model_validate(reply.model_dump())


def draft(description: str, title: str = "A fine title") -> PostDraftForm:
    return PostDraftForm(title=title, description=description)


def write(
    client: ScriptedFakeLLMClient, brief: GatedBrief, credits_line: str | None = None
) -> WrittenPostDraft:
    return write_post_draft(
        brief, NARRATION, llm_client=client, prompt=PROMPT, credits_line=credits_line
    )


def test_one_call_with_the_write_post_step_the_prompt_and_the_material() -> None:
    client = ScriptedFakeLLMClient([draft("Plain words.")])
    written = write(client, make_brief(fact_text="A fact."))
    assert len(client.calls) == 1
    call = client.calls[0]
    assert call.step == "write_post"
    assert call.system_message == "You write post text."
    assert call.schema_name == "PostDraftForm"
    assert call.user_message.startswith("<material>")
    assert NARRATION in call.user_message
    assert written == WrittenPostDraft("A fine title", "Plain words.", [])


def test_the_draft_is_cleaned_up() -> None:
    client = ScriptedFakeLLMClient([draft("Words <here> #lions today.", title="Why #lions <roar>")])
    written = write(client, make_brief(fact_text="A fact."))
    assert written.title == "Why roar"
    assert written.description == "Words here today."


def test_a_description_is_cut_to_leave_room_for_the_credits_line() -> None:
    credits_line = "Photos edited, credited on screen. Licences: https://example.org/by/4.0/"
    client = ScriptedFakeLLMClient([draft("Another sentence here. " * 400)])
    written = write(client, make_brief(fact_text="A fact."), credits_line)
    assert len(written.description) + 2 + len(credits_line) <= 5000


@pytest.mark.parametrize(
    ("fact_text", "description"),
    [
        ("There are 1000 lamps.", "There are 1,000 lamps."),
        ("There are 1,000 lamps.", "There are 1000 lamps."),
        ("It costs 2.5 dollars.", "It costs 2.50 dollars."),
        ("It is 50 percent full.", "It is 50% full and $50 too."),
        ("It was built in 1887.", "Built in 1887."),
        ("It began in the 1960s.", "Big in the 1960s."),
    ],
)
def test_numbers_that_are_in_the_material_need_no_rewrite(fact_text: str, description: str) -> None:
    client = ScriptedFakeLLMClient([draft(description)])
    written = write(client, make_brief(fact_text=fact_text))
    assert len(client.calls) == 1
    assert written.numbers_to_check == []


def test_a_number_found_only_in_a_quote_needs_no_rewrite() -> None:
    client = ScriptedFakeLLMClient([draft("They lit 300 lamps.")])
    brief = make_brief(fact_text="A fact.", quote_text="We lit 300 lamps each night.")
    written = write(client, brief)
    assert len(client.calls) == 1
    assert written.numbers_to_check == []


def test_a_number_in_the_title_is_checked_too() -> None:
    client = ScriptedFakeLLMClient([draft("Fine.", title="7 lamps"), draft("Fine.")])
    written = write(client, make_brief(fact_text="A fact."))
    assert len(client.calls) == 2
    assert written.title == "A fine title"


def test_a_rewrite_that_fixes_the_numbers_is_used_and_nothing_is_left_to_check() -> None:
    client = ScriptedFakeLLMClient(
        [draft("It has 99 lamps.", title="First title"), draft("It has many lamps.", title="New")]
    )
    written = write(client, make_brief(fact_text="A fact."))
    assert [call.step for call in client.calls] == ["write_post", "write_post"]
    assert written == WrittenPostDraft("New", "It has many lamps.", [])
    rewrite_message = client.calls[1].user_message
    assert rewrite_message.startswith(client.calls[0].user_message)
    assert "It has 99 lamps." in rewrite_message
    assert "99" in rewrite_message.split("</first_draft>")[1]
    assert client.calls[1].system_message == client.calls[0].system_message


def test_a_rewrite_that_still_misses_a_number_is_shown_with_the_numbers_to_check() -> None:
    client = ScriptedFakeLLMClient([draft("It has 99 lamps."), draft("It has 98 lamps.")])
    written = write(client, make_brief(fact_text="A fact."))
    assert len(client.calls) == 2  # at most one rewrite
    assert written == WrittenPostDraft("A fine title", "It has 98 lamps.", ["98"])


def test_a_rewrite_that_fails_keeps_the_first_draft_with_its_numbers_listed() -> None:
    client = ScriptedFakeLLMClient([draft("It has 99 lamps."), FAILURE])
    written = write(client, make_brief(fact_text="A fact."))
    assert written == WrittenPostDraft("A fine title", "It has 99 lamps.", ["99"])


def test_a_first_call_that_fails_lets_the_error_through() -> None:
    client = ScriptedFakeLLMClient([FAILURE])
    with pytest.raises(LLMCallError) as raised:
        write(client, make_brief(fact_text="A fact."))
    assert raised.value is FAILURE
    assert len(client.calls) == 1
