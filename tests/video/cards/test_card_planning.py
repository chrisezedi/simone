"""The card planning call: one Opus call, one resend with the problems, then code repairs; the
step fails only when the cards still don't cover the frames, or Opus can't answer."""

import json
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from pydantic import BaseModel

from simone.costs import add_cost
from simone.llm.client import StructuredResult, Usage
from simone.llm.errors import LLMCallError, StepName
from simone.pipeline.prompt_store import FetchedPrompt
from simone.video.cards.card_plan import CardPlan, find_card_plan_problems
from simone.video.cards.card_planning import (
    PLAN_CARDS_PROMPT_NAME,
    CardPlanAndNotes,
    build_card_plan_request,
    plan_the_cards,
)
from simone.video.frame_timing import FrameTime, FrameTimings
from simone.video.video_cost_ledger import CostLedger, CostLimitReachedError
from simone.video.video_steps import VideoStepError
from tests.video.cards.test_card_plan import (
    HYDRO_ALIGNMENT,
    HYDRO_SCRIPT,
    HYDRO_TOTAL,
    good_hydro_plan,
    with_card,
)

TOPIC = "How hydroelectric dams work"
PROMPT = FetchedPrompt(name="video/plan_cards", version=1, text="You plan cards.")
USAGE = Usage(
    model="anthropic/claude-opus-5.5",
    prompt_tokens=5000,
    completion_tokens=3000,
    total_tokens=8000,
    is_byok=True,
    reported_cost=0.0,
    upstream_cost=0.08,
    cost_usd=0.08,
)


def hydro_timings() -> FrameTimings:
    """Each frame starts at its first word; the whole voice lasts ``HYDRO_TOTAL``."""
    starts = [
        next(word.start for word in HYDRO_ALIGNMENT.words if word.frame_number == number)
        for number in range(1, len(HYDRO_SCRIPT.frames) + 1)
    ]
    ends = [*starts[1:], HYDRO_TOTAL]
    frames = [
        FrameTime(start=start, duration=end - start)
        for start, end in zip(starts, ends, strict=True)
    ]
    return FrameTimings(frames=frames, total_seconds=HYDRO_TOTAL, method="word_timings")


@dataclass
class FakeCardPlanner:
    """Answers each structured call with the next plan, charging $0.08 a call."""

    answers: list[CardPlan | LLMCallError]
    calls: list[tuple[StepName, str, str]] = field(default_factory=list)

    def structured_with_usage[T: BaseModel](
        self, step: StepName, *, system: str, user: str, schema: type[T]
    ) -> StructuredResult[T]:
        self.calls.append((step, system, user))
        add_cost("llm", 0.08)
        answer = self.answers.pop(0)
        if isinstance(answer, LLMCallError):
            raise answer
        return StructuredResult(schema.model_validate(answer.model_dump()), USAGE)


def run(planner: FakeCardPlanner, ledger: CostLedger, *, limit: float = 3.0) -> CardPlan:
    return run_with_notes(planner, ledger, limit=limit).plan


def run_with_notes(
    planner: FakeCardPlanner, ledger: CostLedger, *, limit: float = 3.0
) -> CardPlanAndNotes:
    return plan_the_cards(
        topic=TOPIC,
        script=HYDRO_SCRIPT,
        timings=hydro_timings(),
        alignment=HYDRO_ALIGNMENT,
        llm=planner,
        prompt=PROMPT,
        ledger=ledger,
        cost_limit_usd=limit,
    )


def problems_of(plan: CardPlan) -> list[str]:
    return find_card_plan_problems(plan, HYDRO_SCRIPT, HYDRO_ALIGNMENT, HYDRO_TOTAL, topic=TOPIC)


def test_the_prompt_name_is_the_pinned_one() -> None:
    assert PLAN_CARDS_PROMPT_NAME == "video/plan_cards"


def test_the_prompt_file_exists() -> None:
    prompt_file = Path(__file__).parents[3] / "prompts" / "video" / "plan_cards.md"
    assert prompt_file.read_text().strip()


def test_the_request_lists_every_frames_words_with_the_second_each_is_spoken() -> None:
    request = build_card_plan_request(
        topic=TOPIC, script=HYDRO_SCRIPT, timings=hydro_timings(), alignment=HYDRO_ALIGNMENT
    )
    data = json.loads(request.split("<script>\n")[1].split("\n</script>")[0])
    assert data["topic"] == TOPIC
    assert data["total_seconds"] == round(HYDRO_TOTAL, 2)
    assert [frame["number"] for frame in data["frames"]] == [1, 2, 3, 4, 5, 6]
    for number, frame in enumerate(data["frames"], start=1):
        assert frame["voiceover"] == HYDRO_SCRIPT.frames[number - 1].voiceover
        expected_words = [
            {"word": word.text, "second": round(word.start, 2)}
            for word in HYDRO_ALIGNMENT.words
            if word.frame_number == number
        ]
        assert frame["words"] == expected_words
    assert data["frames"][1]["words"][0] == {"word": "Water", "second": 3.6}


def test_a_good_first_answer_is_returned_and_its_cost_recorded(tmp_path: Path) -> None:
    ledger = CostLedger(tmp_path / "cost-ledger.json")
    planner = FakeCardPlanner([good_hydro_plan()])
    assert run(planner, ledger) == good_hydro_plan()
    assert len(planner.calls) == 1
    step, system, user = planner.calls[0]
    assert step == "video_plan_cards"
    assert system == "You plan cards."
    assert "<problems>" not in user
    assert ledger.anthropic_usd() == pytest.approx(0.08)


def test_a_bad_first_answer_is_fixed_by_the_resend(tmp_path: Path) -> None:
    bad = with_card(good_hydro_plan(), 0, headline="Electricity plant")
    assert problems_of(bad)
    planner = FakeCardPlanner([bad, good_hydro_plan()])
    ledger = CostLedger(tmp_path / "cost-ledger.json")
    assert run(planner, ledger) == good_hydro_plan()
    assert len(planner.calls) == 2
    resend = planner.calls[1][2]
    assert "<problems>" in resend
    assert "Electricity plant" in resend
    assert ledger.total_usd() == pytest.approx(0.16)


def test_a_still_bad_answer_is_repaired_in_code(tmp_path: Path) -> None:
    bad = with_card(good_hydro_plan(), 0, headline="Electricity plant")
    planner = FakeCardPlanner([bad, bad])
    plan = run(planner, CostLedger(tmp_path / "cost-ledger.json"))
    assert len(planner.calls) == 2
    assert problems_of(plan) == []
    assert plan.cards[0].headline != "Electricity plant"


def test_a_plan_repaired_in_code_leaves_one_short_note(tmp_path: Path) -> None:
    bad = with_card(good_hydro_plan(), 0, headline="Electricity plant")
    planner = FakeCardPlanner([bad, bad.model_copy(update={"title": "SOLAR FARMS"})])
    planned = run_with_notes(planner, CostLedger(tmp_path / "cost-ledger.json"))
    [note] = planned.notes
    assert note.startswith("The card plan was repaired: ")
    assert "SOLAR FARMS" in note and "(and 1 more)" in note
    assert "\n" not in note


def test_a_plan_opus_got_right_leaves_no_note(tmp_path: Path) -> None:
    bad = with_card(good_hydro_plan(), 0, headline="Electricity plant")
    planner = FakeCardPlanner([bad, good_hydro_plan()])
    assert run_with_notes(planner, CostLedger(tmp_path / "cost-ledger.json")).notes == []


def test_cards_that_still_dont_cover_the_frames_fail_the_step(tmp_path: Path) -> None:
    plan = good_hydro_plan()
    missing_a_frame = plan.model_copy(update={"cards": plan.cards[:-1]})
    planner = FakeCardPlanner([missing_a_frame, missing_a_frame])
    with pytest.raises(VideoStepError) as raised:
        run(planner, CostLedger(tmp_path / "cost-ledger.json"))
    assert len(planner.calls) == 2
    assert raised.value.step == "planning"
    assert raised.value.reason.startswith("The card plan didn't fit the script:")
    assert "[6]" in raised.value.reason


def test_a_failed_opus_call_fails_the_step_in_plain_words(tmp_path: Path) -> None:
    ledger = CostLedger(tmp_path / "cost-ledger.json")
    failure = LLMCallError("video_plan_cards", "truncated", "output hit max tokens", 200)
    with pytest.raises(VideoStepError) as raised:
        run(FakeCardPlanner([failure]), ledger)
    assert raised.value.step == "planning"
    assert raised.value.reason == "Couldn't plan the cards: Opus's answer was cut off"
    assert ledger.total_usd() == pytest.approx(0.08)


def test_a_failed_resend_fails_the_step_in_plain_words(tmp_path: Path) -> None:
    bad = with_card(good_hydro_plan(), 0, headline="Electricity plant")
    failure = LLMCallError("video_plan_cards", "timeout", "took too long", None)
    with pytest.raises(VideoStepError) as raised:
        run(FakeCardPlanner([bad, failure]), CostLedger(tmp_path / "cost-ledger.json"))
    assert raised.value.reason == "Couldn't plan the cards: Opus took too long to answer"


def test_no_call_is_made_when_it_could_go_past_the_cost_limit(tmp_path: Path) -> None:
    planner = FakeCardPlanner([good_hydro_plan()])
    with pytest.raises(CostLimitReachedError):
        run(planner, CostLedger(tmp_path / "cost-ledger.json"), limit=0.10)
    assert planner.calls == []
