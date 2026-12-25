"""The four topics ``seed_finished_videos`` puts on the board: each with a believable fact-checked
brief, a script, and the credits its finished video shows.

Sources are made-up ``example.org`` pages, never real ones. The credits cover what the review
panel has to handle: CC BY photos with an AI picture, CC BY photos and videos of two licence
versions, no CC BY picture at all, and a landscape file that YouTube Shorts refuses.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from agents.research.pipeline.schemas import Cited, Claim, GatedBrief, Quote, Source
from agents.scriptwriter.script_form import HardWord, ScriptForm, ScriptFrame
from agents.video.video_outcome import CreditEntry

CC_BY_4 = "https://creativecommons.org/licenses/by/4.0/"
CC_BY_3 = "https://creativecommons.org/licenses/by/3.0/"
VOICE_CREDIT: CreditEntry = {"kind": "voice", "text": "AI narration (Qwen)"}


@dataclass(frozen=True)
class SeedFact:
    text: str
    quote: str


@dataclass(frozen=True)
class SeedFrame:
    title: str
    scene: str
    voiceover: str
    on_screen_text: str
    fact_ids: tuple[str, ...]


@dataclass(frozen=True)
class SeedTopic:
    """One board topic with everything its brief, script and video need."""

    topic: str
    answer: str
    facts: tuple[SeedFact, ...]
    hook: str
    closing_line: str
    hard_word: HardWord
    frames: tuple[SeedFrame, ...]
    credits: tuple[CreditEntry, ...]
    video_shape: Literal["vertical", "landscape"]
    is_already_on_youtube: bool = False  # posted there and nowhere else

    def to_gated_brief(self) -> GatedBrief:
        claims = [
            Claim(
                id=f"C{number}",
                text=fact.text,
                quotes=[Quote(source_id=_source_id(number), text=fact.quote)],
                source_ids=[_source_id(number)],
                support="single_source",
                disputed=False,
                hook_potential=number == 1,
            )
            for number, fact in enumerate(self.facts, start=1)
        ]
        return GatedBrief(
            topic=self.topic,
            topic_type="evergreen",
            researched_at=datetime(2026, 12, 14, 10, 0, tzinfo=UTC),
            summary=None,
            angle=None,
            claims=claims,
            key_points=[],
            caveats=[],
            sources=[
                Source(
                    id=_source_id(number),
                    title=f"{self.topic} (reference page {number})",
                    url=f"https://example.org/{number}/{_slug(self.topic)}",
                    publisher="example.org",
                )
                for number in (1, 2)
            ],
            angle_question=self.topic,
            angle_source="owner",
            answer=Cited(text=self.answer, claim_ids=["C1", "C2"]),
        )

    def to_script(self) -> ScriptForm:
        narration = " ".join(frame.voiceover for frame in self.frames)
        other_hooks = (
            f"Nobody tells you the real reason behind this: {self.topic.lower()}",
            f"You have seen it a hundred times, but {self.topic.lower()}",
        )
        return ScriptForm(
            hook_options=[self.hook, *other_hooks],
            hook_choice_reason=(
                "The first option is a direct question a stranger can answer in their head and "
                "then wants checked; the other two are vaguer."
            ),
            chosen_hook=self.hook,
            answer=self.answer,
            closing_line=self.closing_line,
            hard_words=[self.hard_word],
            narration=narration,
            message=self.topic,
            arc="Hook → Cause → Effect → Ending",
            frames=[
                ScriptFrame(
                    title=frame.title,
                    duration_seconds=6.0,
                    scene=frame.scene,
                    voiceover=frame.voiceover,
                    on_screen_text=frame.on_screen_text,
                    facts=list(frame.fact_ids),
                )
                for frame in self.frames
            ],
        )


def _source_id(fact_number: int) -> str:
    return "S1" if fact_number % 2 else "S2"


def _slug(topic: str) -> str:
    return "".join(letter if letter.isalnum() else "-" for letter in topic.lower()).strip("-")


def _commons_credit(
    subject: str, licence: str, licence_url: str, media: str = "photo"
) -> CreditEntry:
    return {
        "kind": "commons_photo",
        "media": media,
        "subject": subject,
        "title": f"File:{subject}.jpg",
        "creator": "A. Photographer",
        "licence": licence,
        "licence_url": licence_url,
        "source_page": f"https://commons.wikimedia.org/wiki/File:{_slug(subject)}.jpg",
    }


def _ai_picture(subject: str) -> CreditEntry:
    return {"kind": "ai_picture", "subject": subject, "version": None, "model": "Seedream 5.5"}


FLAMINGOS = SeedTopic(
    topic="Why do flamingos stand on one leg?",
    answer=(
        "Standing on one leg lets a flamingo rest with little muscle effort and lose less body "
        "heat to the water."
    ),
    facts=(
        SeedFact(
            "A flamingo's leg can lock in place, so it stays upright without tiring.",
            "The bird's leg locks into a stable position, holding it up with little muscle work.",
        ),
        SeedFact(
            "Standing on one leg keeps one leg out of cold water, which saves body heat.",
            "Tucking a leg away reduces the amount of heat lost to the water around the bird.",
        ),
        SeedFact(
            "Flamingos often rest on one leg for long stretches, even while asleep.",
            "Flamingos were seen resting on a single leg for long periods, asleep or awake.",
        ),
        SeedFact(
            "Flamingos swap which leg they stand on from time to time.",
            "Birds changed the leg they stood on several times during a long rest.",
        ),
        SeedFact(
            "Their legs are long and thin, so they lose heat quickly in water.",
            "Long, thin legs with little feathering lose heat fast when standing in water.",
        ),
        SeedFact(
            "Flamingos live in shallow lakes and lagoons, often in large flocks.",
            "The birds gather in large flocks on shallow lakes and coastal lagoons.",
        ),
        SeedFact(
            "A flamingo's knee is really its ankle, which is why the leg seems to bend backwards.",
            "What looks like a backwards knee is the ankle joint; the true knee is higher up.",
        ),
        SeedFact(
            "Some scientists think the pose may also help the bird stay still while it sleeps.",
            "Researchers suggest the single-leg pose may support steady, motionless sleep.",
        ),
    ),
    hook="Why can a flamingo stand on one leg all day without getting tired?",
    closing_line="One leg saves effort and heat, which is why flamingos rest that way.",
    hard_word=HardWord(word="lagoon", how_it_is_said="a calm, shallow lake by the sea"),
    frames=(
        SeedFrame(
            "Hook",
            "A flamingo on one leg in shallow water at dusk.",
            "Why can a flamingo stand on one leg all day without getting tired?",
            "One leg?",
            ("C1",),
        ),
        SeedFrame(
            "Heat",
            "Flamingo legs in cold, shining water.",
            "Their long thin legs lose heat fast in water, so tucking one away keeps it warm.",
            "Less heat lost",
            ("C2", "C5"),
        ),
        SeedFrame(
            "Lock",
            "A close view of a flamingo's leg joint.",
            "The leg also locks in place, so the bird holds itself up with almost no effort.",
            "A leg that locks",
            ("C1",),
        ),
        SeedFrame(
            "Ending",
            "A flock resting together in a lagoon.",
            "One leg saves effort and heat, which is why flamingos rest that way.",
            "Rest, the flamingo way",
            ("C3",),
        ),
    ),
    credits=(
        _commons_credit("Flamingo at dusk", "CC BY 4.0", CC_BY_4),
        _commons_credit("Flamingo flock", "CC BY 4.0", CC_BY_4),
        _ai_picture("A flamingo's locked leg"),
        VOICE_CREDIT,
    ),
    video_shape="vertical",
)

HONEY = SeedTopic(
    topic="How do bees make honey?",
    answer=(
        "Bees collect nectar, mix it with enzymes in their bodies, and fan it in the hive until "
        "most of the water is gone."
    ),
    facts=(
        SeedFact(
            "Worker bees collect nectar from flowers and carry it in a special honey stomach.",
            "Foragers store the nectar they collect in a honey stomach, separate from their gut.",
        ),
        SeedFact(
            "Enzymes in the bee's body begin turning the nectar's sugars into simpler ones.",
            "Enzymes added to the nectar start breaking its sugars down into simpler sugars.",
        ),
        SeedFact(
            "Back in the hive, the nectar is passed from bee to bee before it is stored.",
            "In the hive the nectar passes mouth to mouth between workers before storage.",
        ),
        SeedFact(
            "Bees fan their wings over the cells to dry the nectar out.",
            "Workers fan the open cells with their wings to evaporate the water from the nectar.",
        ),
        SeedFact(
            "Honey is sealed under wax caps when it is ripe enough to keep.",
            "When ripe, the honey is capped with wax to keep it sealed in its cell.",
        ),
        SeedFact(
            "Nectar is mostly water, while finished honey holds much less.",
            "Fresh nectar is mostly water; ripe honey is thick and holds far less of it.",
        ),
        SeedFact(
            "A colony makes honey to feed itself through winter, when few flowers bloom.",
            "The colony stores honey as winter food, when there is little nectar to gather.",
        ),
        SeedFact(
            "One bee makes only a tiny amount of honey in her whole life.",
            "A single worker makes only a small fraction of a teaspoon of honey in her lifetime.",
        ),
    ),
    hook="Bees never make honey the way you think. What do they really do?",
    closing_line="Nectar in, wings fanning, wax on top: that is how bees make honey.",
    hard_word=HardWord(word="nectar", how_it_is_said="the sweet juice inside a flower"),
    frames=(
        SeedFrame(
            "Hook",
            "A bee on a flower, close up.",
            "Bees never make honey the way you think. What do they really do?",
            "Honey, really?",
            ("C1",),
        ),
        SeedFrame(
            "Gathering",
            "Foragers returning to the hive.",
            "They carry nectar in a honey stomach, and enzymes start changing its sugars.",
            "Nectar and enzymes",
            ("C1", "C2"),
        ),
        SeedFrame(
            "Drying",
            "Workers fanning open honey cells.",
            "Back home, workers fan their wings over it until most of the water is gone.",
            "Fanning it dry",
            ("C4", "C6"),
        ),
        SeedFrame(
            "Ending",
            "Wax-capped honeycomb.",
            "Nectar in, wings fanning, wax on top: that is how bees make honey.",
            "Sealed with wax",
            ("C5",),
        ),
    ),
    credits=(
        _commons_credit("Honey bee on a flower", "CC BY 4.0", CC_BY_4),
        _commons_credit("Bees fanning honey cells", "CC BY 3.0", CC_BY_3, media="video"),
        _commons_credit("Capped honeycomb", "CC BY 3.0", CC_BY_3),
        VOICE_CREDIT,
    ),
    video_shape="vertical",
    is_already_on_youtube=True,
)

GARBAGE_PATCH = SeedTopic(
    topic="What is the Great Pacific Garbage Patch?",
    answer=(
        "It is a huge area of the North Pacific where ocean currents gather floating plastic, "
        "mostly in small pieces."
    ),
    facts=(
        SeedFact(
            "The patch sits in the North Pacific, between Hawaii and California.",
            "The garbage patch lies in the North Pacific Ocean between Hawaii and California.",
        ),
        SeedFact(
            "A slow, circling current called a gyre pulls floating waste into the area.",
            "A rotating system of currents, a gyre, draws floating debris towards its centre.",
        ),
        SeedFact(
            "Most of the plastic is in small pieces, not whole bottles or bags.",
            "Much of the debris is made of small plastic fragments, not large intact objects.",
        ),
        SeedFact(
            "It is not a solid island you could stand on.",
            "The patch is not a solid mass; the debris is spread through the water.",
        ),
        SeedFact(
            "Fishing nets make up a large share of the larger pieces.",
            "Discarded fishing gear makes up a large share of the bigger items found there.",
        ),
        SeedFact(
            "Sunlight and waves break plastic into ever smaller pieces over time.",
            "Sunlight and wave action break plastic down into smaller and smaller fragments.",
        ),
        SeedFact(
            "Sea animals can mistake small plastic pieces for food.",
            "Seabirds and fish can mistake small plastic fragments for food.",
        ),
        SeedFact(
            "Cleaning up the open ocean is hard because the debris is spread over a vast area.",
            "Because the debris is spread over a vast area, open-ocean cleanup is very difficult.",
        ),
    ),
    hook="There is a garbage patch in the Pacific, but you could not stand on it. Why?",
    closing_line="It is less an island of trash and more a soup of plastic.",
    hard_word=HardWord(word="gyre", how_it_is_said="a huge slow whirlpool of ocean current"),
    frames=(
        SeedFrame(
            "Hook",
            "A wide empty ocean at sunrise.",
            "There is a garbage patch in the Pacific, but you could not stand on it. Why?",
            "Not an island",
            ("C4",),
        ),
        SeedFrame(
            "Gyre",
            "A map with currents circling the North Pacific.",
            "A huge slow whirlpool of current pulls floating waste into one region.",
            "A whirlpool of current",
            ("C2", "C1"),
        ),
        SeedFrame(
            "Pieces",
            "Close view of tiny plastic pieces in water.",
            "Sunlight and waves break plastic into tiny pieces that spread through the water.",
            "Tiny pieces",
            ("C3", "C6"),
        ),
        SeedFrame(
            "Ending",
            "A fishing net drifting at sea.",
            "It is less an island of trash and more a soup of plastic.",
            "A soup of plastic",
            ("C5",),
        ),
    ),
    credits=(
        _commons_credit(
            "Ocean at sunrise", "CC0 1.0", "https://creativecommons.org/publicdomain/zero/1.0/"
        ),
        _commons_credit("Plastic fragments", "Public domain", ""),
        VOICE_CREDIT,
    ),
    video_shape="vertical",
)

BLUE_SKY = SeedTopic(
    topic="Why is the sky blue?",
    answer=(
        "Air scatters short blue light from the sun far more than long red light, so blue "
        "reaches your eyes from every part of the sky."
    ),
    facts=(
        SeedFact(
            "Sunlight looks white but is a mix of all the colours of the rainbow.",
            "White sunlight is a mixture of all the colours of the visible spectrum.",
        ),
        SeedFact(
            "Air molecules scatter short wavelengths of light, like blue, more than long ones.",
            "Gas molecules in the air scatter blue light much more strongly than red light.",
        ),
        SeedFact(
            "This kind of scattering is called Rayleigh scattering.",
            "Light scattered by particles much smaller than its wavelength is Rayleigh scattering.",
        ),
        SeedFact(
            "Violet scatters even more, but the sun gives off less of it and eyes see it poorly.",
            "Violet scatters more than blue, but the sun emits less of it and eyes see it less.",
        ),
        SeedFact(
            "At sunset, light travels through more air, so most blue is scattered away.",
            "At sunrise and sunset sunlight crosses more air, leaving mostly orange and red.",
        ),
        SeedFact(
            "On the Moon there is almost no air, so the sky looks black even by day.",
            "With almost no atmosphere, the Moon's sky is black even in daylight.",
        ),
        SeedFact(
            "Clouds look white because their droplets scatter all colours about equally.",
            "Cloud droplets are large enough to scatter all colours of light about equally.",
        ),
        SeedFact(
            "The blue we see is scattered sunlight reaching us from all directions.",
            "Scattered sunlight reaches the eye from every direction in the sky, giving it colour.",
        ),
    ),
    hook="Sunlight is white. So why is the sky blue?",
    closing_line="The sky is blue because air scatters blue light across the whole sky.",
    hard_word=HardWord(
        word="Rayleigh scattering", how_it_is_said="light bouncing off tiny bits of air"
    ),
    frames=(
        SeedFrame(
            "Hook",
            "A clear blue sky over a field.",
            "Sunlight is white. So why is the sky blue?",
            "Why blue?",
            ("C1",),
        ),
        SeedFrame(
            "Scattering",
            "A beam of light hitting air, drawn as bouncing colours.",
            "Air bounces blue light around far more than red, so blue reaches you from everywhere.",
            "Blue bounces most",
            ("C2", "C8"),
        ),
        SeedFrame(
            "Sunset",
            "An orange sunset.",
            "At sunset the light crosses more air, so the blue is gone and orange is left.",
            "Sunset orange",
            ("C5",),
        ),
        SeedFrame(
            "Ending",
            "The black sky of the Moon.",
            "The sky is blue because air scatters blue light across the whole sky.",
            "No air, no blue",
            ("C6",),
        ),
    ),
    credits=(
        _commons_credit("Blue sky over a field", "CC BY 4.0", CC_BY_4),
        _commons_credit("Sunset over hills", "CC BY 4.0", CC_BY_4),
        VOICE_CREDIT,
    ),
    video_shape="landscape",
)

SEED_TOPICS = (FLAMINGOS, HONEY, GARBAGE_PATCH, BLUE_SKY)
