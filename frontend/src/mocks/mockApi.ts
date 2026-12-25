import { delay, http, HttpResponse, type JsonBodyType } from "msw"

import type {
  BriefOut,
  BriefSummaryOut,
  CardDeliveryOut,
  CardOut,
  CreateBriefResponse,
  ErrorOut,
  MakeVideoResponse,
  StopVideoResponse,
} from "@/api/generated"

import {
  API_ERRORS,
  NO_ANGLE,
  REASONS,
  type AngleOnCard,
  type QuestionOnBrief,
  briefDetail,
  briefItem,
  couldntFinishCard,
  failedChecksCard,
  octopusBrief,
  ownerQuestion,
  questionBrief,
  readyCard,
  runningCard,
  simonesAngle,
  simonesSecondAngle,
  TOTAL_STEPS,
  VIDEO_REASONS,
  madeVideo,
  movedToIssues,
  scriptReadyCard,
  videoInScriptReadyCard,
  videoReadyCard,
  videoStep,
  withOwnerNote,
} from "./fixtures"
import type { OwnerNote } from "@/api/ownerNote"
import { hasPassedBrief, hasWorkInProgress } from "@/board/cardDisplay"

import { createMockAccounts } from "./mockAccounts"
import { createMockPosts } from "./mockPosts"

/**
 * Mock mode's fake API (ADR 0017): scripted flows that move through the steps on a timer, so
 * every state can be seen without the backend or any paid call. Reload the page to replay.
 *
 * - `?mock=down`: the API is down from the start (first-load offline).
 * - `?mock=flaky`: the API goes down 20 s after load for 15 s (connection lost, then back).
 * - Add topic: a topic containing "reject" is refused with 400 (as is one over 200 characters),
 *   "not running" or "shutdown" with the API's two 503s, and "unreachable" gets no answer at all;
 *   any other topic starts a normal run. The refusal words are the backend's own (`API_ERRORS`).
 * - Angle first: a topic ending in "?" shows as "Your question" from the start, as the backend
 *   decides it in code; any other new topic gets a sample "Simone's angle" once step 1 is done.
 * - Simone's second angle: one topic is researched on its second try (and then fails, naming the
 *   second question), and one ready brief passed on its second try; both panels name the first
 *   angle and why it didn't work.
 * - Videos: one card of each video state, and Make video on a script-ready card waits a moment,
 *   steps through the 7 editorial video steps, then moves to Video ready. Stop fails a
 *   waiting or making video with "Video stopped"; Retry on a failed one starts it again.
 * - Posts (Publish on a finished video): see `mockPosts.ts`. Open the board with
 *   `?mockaccount=connected` to have both accounts connected; "Why the ocean is salty" has a draft that fails, "How glaciers
 *   move" one with numbers to check, "Why the sky is blue" a moved file, "How bridges stay up" a
 *   draft that is written.
 * - Published and Issues: "Why volcanoes erupt" is on YouTube only, "Why cats land on their feet"
 *   is on YouTube but failed on Instagram, and "Why leaves change
 *   colour" waits in Issues with a note. Move to Issues and the note box work on every card, as
 *   the API's do (a note over 5000 characters is refused with 400).
 * - Connected accounts (`?page=connected-accounts`): `?mockaccount=` picks the YouTube row's state:
 *   `not_connected` (the default), `connected`, `soon`, `ran_out`, `keys_missing` or
 *   `other_channel`; see `mockAccounts.ts`.
 */

const WAIT_MS = 3000 // "Waiting to start" before step 1
const STEP_MS = 4000

/** The editorial video's step labels, as `src/simone/video/cards/card_steps.py` names them. */
const VIDEO_STEP_LABELS = [
  "Voicing",
  "Timing",
  "Planning cards",
  "Finding pictures",
  "Checking",
  "Rendering",
  "Saving",
]
const FINDING_PICTURES_STEP = 4

/** A video asked for at `startedAt`: waiting, then one step every `STEP_MS`, then made. */
function mockVideoCard(card: CardOut, startedAt: number, now: number): CardOut {
  const elapsed = now - startedAt
  if (elapsed < WAIT_MS)
    return { ...card, state: "waiting_for_video", step: null }
  const index = Math.floor((elapsed - WAIT_MS) / STEP_MS)
  const label = VIDEO_STEP_LABELS[index]
  if (label === undefined)
    return { ...card, column: "video_ready", state: "video_ready", step: null }
  return { ...card, state: "making_video", step: videoStep(index + 1, label) }
}

type Ending =
  | { kind: "card"; card: CardOut }
  /** A state this board version doesn't know: served as raw JSON, outside the generated types. */
  | { kind: "unknown" }

type Flow = {
  id: string
  topic: string
  startedAt: number
  /** The last step reached before the run ends. */
  lastStep: number
  ending: Ending
  /** The question the brief answers; `NO_ANGLE` for an old brief. */
  angle: AngleOnCard
}

/** The step after which the question shows: the owner's at once, Simone's once planning is done. */
function angleShownFromStep(angle: AngleOnCard): number {
  return angle.angle_source === "simone" ? 2 : 0
}

/** The card with the flow's question on it, once the run has reached the point it is known. */
function withAngle(card: CardOut, flow: Flow, step: number): CardOut {
  return step >= angleShownFromStep(flow.angle)
    ? { ...card, ...flow.angle }
    : card
}

/** A new topic's question in mock mode: the owner's when it ends in "?", else a sample angle. */
function mockAngleFor(topic: string): AngleOnCard {
  return topic.endsWith("?")
    ? ownerQuestion(topic)
    : simonesAngle(`What is a sample question about “${topic}”?`)
}

/** A list item whose card is deliberately outside the generated unions. */
type RawItem = Omit<BriefSummaryOut, "card"> & {
  card: {
    column: string
    state: string
    step: null
    reason: null
    fact_count: null
  }
}

/** The flow's item, or `null` once it has ended in a state the board doesn't know. */
function typedFlowItem(flow: Flow, now: number): BriefSummaryOut | null {
  const elapsed = now - flow.startedAt
  const createdAt = new Date(flow.startedAt)
  const base = { id: flow.id, topic: flow.topic, createdAt }
  if (elapsed < WAIT_MS)
    return briefItem({ ...base, card: withAngle(runningCard(null), flow, 0) })
  const step = Math.floor((elapsed - WAIT_MS) / STEP_MS) + 1
  if (step <= flow.lastStep)
    return briefItem({
      ...base,
      card: withAngle(runningCard(step), flow, step),
    })

  const finishedAt = new Date(
    flow.startedAt + WAIT_MS + flow.lastStep * STEP_MS
  )
  if (flow.ending.kind === "card")
    return briefItem({
      ...base,
      card: withAngle(flow.ending.card, flow, flow.lastStep + 1),
      finishedAt,
    })
  return null
}

function flowItem(flow: Flow, now: number): BriefSummaryOut | RawItem {
  const item = typedFlowItem(flow, now)
  if (item !== null) return item
  const finishedAt = new Date(
    flow.startedAt + WAIT_MS + flow.lastStep * STEP_MS
  )
  const typed = briefItem({
    id: flow.id,
    topic: flow.topic,
    createdAt: new Date(flow.startedAt),
    card: readyCard(0),
    finishedAt,
  })
  return {
    ...typed,
    card: {
      column: "scriptwriting",
      state: "scripting",
      step: null,
      reason: null,
      fact_count: null,
    },
  }
}

/**
 * A card that failed its checks: no brief was saved, but the facts that didn't pass are, with the
 * judges' reasons (samples that say they are ones).
 */
function failedChecksBrief(item: BriefSummaryOut): BriefOut {
  return {
    ...briefDetail(item, null, [
      {
        id: "c9",
        fact: "A sample removed fact: in mock mode every failed card gets this one.",
        quotes: [],
        removed_by: "Accuracy check",
        reason: "A sample reason: the sources say something different.",
        sources: [],
      },
    ]),
    fact_check_counts: {
      checked: 8,
      passed: 6,
      unsure: 1,
      removed: 1,
      needed: 8,
    },
    unsure_facts: [
      {
        id: "c3",
        fact: "A sample unsure fact: in mock mode every failed card gets this one.",
        reason: "A sample reason: only one source mentions it.",
      },
    ],
  }
}

/**
 * The brief behind a ready card. The seeded octopus brief is written out in full; every other
 * ready topic gets a short sample that says it is one, with the same parts (an unsure fact and a
 * removed one), so mock mode never passes off made-up research as real.
 */
function mockBrief(item: BriefSummaryOut): BriefOut {
  const angle: QuestionOnBrief = {
    angle_question: item.angle_question,
    angle_source: item.angle_source,
  }
  if (item.topic.toLowerCase().includes("octopus")) {
    const { brief, removedFacts } =
      angle.angle_question === null
        ? octopusBrief(item.topic)
        : questionBrief(item.topic, angle)
    return briefDetail(item, brief, removedFacts)
  }
  return briefDetail(
    item,
    {
      topic: item.topic,
      topic_type: "evergreen",
      researched_at: item.finished_at ?? item.created_at,
      summary: {
        text: `A sample brief for “${item.topic}”: in mock mode every new topic gets this one.`,
        claim_ids: ["c1"],
      },
      angle: null,
      ...angle,
      answer:
        angle.angle_question === null
          ? null
          : {
              text: "A sample answer: in mock mode every question gets this one.",
              claim_ids: ["c1"],
            },
      answer_is_checked: angle.angle_question !== null,
      key_points: [],
      claims: [
        {
          id: "c1",
          text: "This fact passed every check.",
          quotes: [{ source_id: "s1", text: "A quote from the source page." }],
          source_ids: ["s1"],
          support: "corroborated",
          disputed: false,
          hook_potential: false,
          checked: "pass",
          unsure_reason: null,
        },
        {
          id: "c2",
          text: "This fact is marked unsure.",
          quotes: [
            { source_id: "s1", text: "A quote that only half supports it." },
          ],
          source_ids: ["s1"],
          support: "single_source",
          disputed: false,
          hook_potential: false,
          checked: "unsure",
          unsure_reason:
            "The judges couldn't agree that the quote supports it.",
        },
      ],
      caveats: [],
      sources: [
        {
          id: "s1",
          title: "Example source",
          url: "https://www.example.org/",
          publisher: "Example",
          author: null,
          published_date: null,
        },
      ],
    },
    [
      {
        id: "c3",
        fact: "This fact was removed by the gate.",
        quotes: [],
        removed_by: "Quote check",
        reason: "Its quote wasn't on the source page.",
        sources: ["https://www.example.org/"],
      },
    ]
  )
}

export type MockApi = {
  /** `GET /briefs`, with its `?status=` and `?active=true` filters applied as the API does. */
  listBody: (now: number, url: string) => JsonBodyType
  addTopic: (topic: string, now: number) => string
  /** `POST /briefs/{id}/video`: `true` when the card could make one (script ready or failed). */
  makeVideo: (id: string, now: number) => boolean
  /** `POST /briefs/{id}/video/stop`: `true` when its video was waiting or being made. */
  stopVideo: (id: string, now: number) => boolean
  /** The topic of a card by id, or a placeholder when there is none (the post routes use it). */
  topicOf: (id: string, now: number) => string
  /** `GET /briefs/{id}`: the brief of a passed card, or `undefined` (the API's 404) otherwise. */
  briefBody: (id: string, now: number) => BriefOut | undefined
  /** `POST /briefs/{id}/move-to-issues`: the card now in Issues, or `undefined` (404) when unknown. */
  moveToIssues: (id: string, now: number) => CardOut | undefined
  /** `PUT /briefs/{id}/note`: the card with its note saved, or `undefined` (404) when unknown. */
  saveOwnerNote: (
    id: string,
    note: OwnerNote,
    now: number
  ) => CardOut | undefined
}

/** The most a note may hold once trimmed, as the API allows. */
export const OWNER_NOTE_MAX_CHARACTERS = 5000

/** A note as mock mode keeps it once saved: trimmed text (`null` once cleared) and its tick. */
type SavedOwnerNote = { note: string | null; addressed: boolean }

export function createMockApi(
  loadedAt: number,
  /** Whether a finished video's post draft is being written; its card then says so. */
  isWritingPost: (id: string) => boolean = () => false,
  /** How posting the video to each platform went; the card shows a line for each. */
  deliveriesOf: (id: string) => CardDeliveryOut[] = () => []
): MockApi {
  let nextId = 100
  const newId = () => `b_mock_${String(nextId++).padStart(4, "0")}`
  const flows: Flow[] = []
  const startFlow = (
    topic: string,
    startedAt: number,
    lastStep: number,
    ending: Ending,
    angle: AngleOnCard = NO_ANGLE
  ) => {
    const id = newId()
    flows.push({ id, topic, startedAt, lastStep, ending, angle })
    return id
  }

  // Day one, as with the real local data: two retired briefs and one ready one.
  const old = loadedAt - 3 * 24 * 60 * 60_000
  const seeded: BriefSummaryOut[] = [
    briefItem({
      id: "b_mock_0001",
      topic: "El nino",
      card: failedChecksCard(REASONS.RETIRED, 11),
      createdAt: new Date(old),
      finishedAt: new Date(old + 5 * 60_000),
    }),
    briefItem({
      id: "b_mock_0002",
      topic: "El niño and the monsoon",
      card: failedChecksCard(REASONS.RETIRED, 9),
      createdAt: new Date(old + 60 * 60_000),
      finishedAt: new Date(old + 66 * 60_000),
    }),
    briefItem({
      id: "b_mock_0003",
      topic: "Why octopuses have three hearts",
      card: readyCard(14, ownerQuestion("Why octopuses have three hearts")),
      createdAt: new Date(old + 2 * 60 * 60_000),
      finishedAt: new Date(old + 2 * 60 * 60_000 + 4 * 60_000),
    }),
    briefItem({
      id: "b_mock_0004",
      topic: "Hidden rules of Antarctic stamp collecting",
      card: readyCard(
        9,
        simonesSecondAngle(
          "Why do collectors prize stamps posted in Antarctica?",
          "Which Antarctic stamp sold for the most in 2026?",
          "Not enough facts found"
        )
      ),
      createdAt: new Date(old + 3 * 60 * 60_000),
      finishedAt: new Date(old + 3 * 60 * 60_000 + 7 * 60_000),
    }),
    briefItem({
      id: "b_mock_0005",
      topic: "How a piston engine works",
      card: scriptReadyCard(
        12,
        simonesAngle("Why does a piston engine need four strokes?")
      ),
      createdAt: new Date(old + 4 * 60 * 60_000),
      finishedAt: new Date(old + 4 * 60 * 60_000 + 6 * 60_000),
    }),
    briefItem({
      id: "b_mock_0006",
      topic: "How tides work",
      card: videoInScriptReadyCard("waiting_for_video", 10),
      createdAt: new Date(old + 5 * 60 * 60_000),
      finishedAt: new Date(old + 5 * 60 * 60_000 + 5 * 60_000),
    }),
    briefItem({
      id: "b_mock_0007",
      topic: "Why cats purr",
      card: videoInScriptReadyCard("making_video", 13, {
        step: videoStep(FINDING_PICTURES_STEP, "Finding pictures"),
      }),
      createdAt: new Date(old + 6 * 60 * 60_000),
      finishedAt: new Date(old + 6 * 60 * 60_000 + 5 * 60_000),
    }),
    briefItem({
      id: "b_mock_0008",
      topic: "The first photograph",
      card: videoInScriptReadyCard("video_failed", 8, {
        reason: VIDEO_REASONS.COST_LIMIT,
      }),
      createdAt: new Date(old + 7 * 60 * 60_000),
      finishedAt: new Date(old + 7 * 60 * 60_000 + 5 * 60_000),
    }),
    briefItem({
      id: "b_mock_0009",
      topic: "How bridges stay up",
      card: videoReadyCard(15),
      createdAt: new Date(old + 8 * 60 * 60_000),
      finishedAt: new Date(old + 8 * 60 * 60_000 + 5 * 60_000),
    }),
    briefItem({
      id: "b_mock_0010",
      topic: "Why the sky is blue",
      card: videoReadyCard(11, "video_missing"),
      createdAt: new Date(old + 9 * 60 * 60_000),
      finishedAt: new Date(old + 9 * 60 * 60_000 + 5 * 60_000),
    }),
    briefItem({
      id: "b_mock_0011",
      topic: "Why the ocean is salty",
      card: videoReadyCard(10),
      createdAt: new Date(old + 10 * 60 * 60_000),
      finishedAt: new Date(old + 10 * 60 * 60_000 + 5 * 60_000),
    }),
    briefItem({
      id: "b_mock_0012",
      topic: "How glaciers move",
      card: videoReadyCard(13),
      createdAt: new Date(old + 11 * 60 * 60_000),
      finishedAt: new Date(old + 11 * 60 * 60_000 + 5 * 60_000),
    }),
    briefItem({
      id: "b_mock_0013",
      topic: "Why volcanoes erupt",
      card: videoReadyCard(12),
      createdAt: new Date(old + 12 * 60 * 60_000),
      finishedAt: new Date(old + 12 * 60 * 60_000 + 5 * 60_000),
    }),
    briefItem({
      id: "b_mock_0014",
      topic: "Why leaves change colour",
      card: withOwnerNote(
        movedToIssues(scriptReadyCard(9)),
        "The script repeats the same fact twice in the middle."
      ),
      createdAt: new Date(old + 13 * 60 * 60_000),
      finishedAt: new Date(old + 13 * 60 * 60_000 + 5 * 60_000),
    }),
    briefItem({
      id: "b_mock_0015",
      topic: "Why cats land on their feet",
      card: videoReadyCard(14),
      createdAt: new Date(old + 14 * 60 * 60_000),
      finishedAt: new Date(old + 14 * 60 * 60_000 + 5 * 60_000),
    }),
  ]
  // What the owner did to cards in mock mode, by id: moved to Issues, and the note saved.
  const cardsMovedToIssues = new Set<string>()
  const ownerNotes = new Map<string, SavedOwnerNote>()
  /** The card with the owner's moves and notes applied, as the API would serve it. */
  const applyOwnerChanges = (item: BriefSummaryOut): BriefSummaryOut => {
    let card = item.card
    if (cardsMovedToIssues.has(item.id)) card = movedToIssues(card)
    const saved = ownerNotes.get(item.id)
    if (saved !== undefined)
      card = { ...card, note: saved.note, note_addressed: saved.addressed }
    return card === item.card ? item : { ...item, card }
  }
  /** Every card the board knows by id (flows that ended unknown aside), with the owner's marks. */
  const allKnownCardsWithOwnerChanges = (now: number): BriefSummaryOut[] =>
    [...flows.map((flow) => typedFlowItem(flow, now)), ...seededNow(now)]
      .filter((candidate) => candidate !== null)
      .map(applyOwnerChanges)
  const cardOf = (id: string, now: number): CardOut | undefined =>
    allKnownCardsWithOwnerChanges(now).find((candidate) => candidate.id === id)
      ?.card
  // When each seeded card's video was asked for in mock mode (Make video or Retry), by id, and
  // the cards whose video was stopped.
  const videosAskedAt = new Map<string, number>()
  const videosStopped = new Set<string>()
  /** The card with its post's draft and deliveries; posted anywhere, it is Published. */
  const withPostOnCard = (card: CardOut, id: string): CardOut => {
    const deliveries = deliveriesOf(id)
    const isPosted = deliveries.some(({ status }) => status === "posted")
    return {
      ...card,
      ...(isPosted && { column: "published" }),
      is_writing_post: isWritingPost(id),
      deliveries,
    }
  }
  const seededNow = (now: number): BriefSummaryOut[] =>
    seeded.map((item) => {
      if (videosStopped.has(item.id))
        return {
          ...item,
          card: {
            ...item.card,
            column: "script_ready",
            state: "video_failed",
            step: null,
            reason: VIDEO_REASONS.STOPPED,
          },
        }
      const askedAt = videosAskedAt.get(item.id)
      if (askedAt !== undefined)
        return { ...item, card: mockVideoCard(item.card, askedAt, now) }
      return { ...item, card: withPostOnCard(item.card, item.id) }
    })

  // Staggered so they don't all move at once. All are already under way when the page loads: the
  // board only learns of a new topic from the full list (on open, focus, or after Add topic), as
  // with the real API, where topics are only added through the board.
  startFlow(
    "How bees choose a new home",
    loadedAt,
    TOTAL_STEPS,
    { kind: "card", card: readyCard(12) },
    ownerQuestion("How bees choose a new home")
  )
  startFlow(
    "The history of the paperclip",
    loadedAt - 1500,
    TOTAL_STEPS,
    { kind: "card", card: failedChecksCard(REASONS.FACTS_FAILED, 6) },
    simonesAngle("Who really invented the paperclip?")
  )
  startFlow(
    "Why the Roman Empire fell",
    loadedAt - 2200,
    5,
    {
      kind: "card",
      card: failedChecksCard(
        `${REASONS.MAIN_ANSWER_FAILED}: Why did the western Roman Empire fall?`,
        null,
        simonesAngle("Why did the western Roman Empire fall?")
      ),
    },
    simonesAngle("Why did the western Roman Empire fall?")
  )
  startFlow(
    "Lost cities of the Kalahari",
    loadedAt - 3000,
    2,
    {
      kind: "card",
      card: couldntFinishCard(
        `${REASONS.NOT_ENOUGH_SOURCES_FOR}Is there really a lost city under the Kalahari sand?`
      ),
    },
    simonesAngle("Is there really a lost city under the Kalahari sand?")
  )
  startFlow(
    "The 1923 Tokyo trolley strike",
    loadedAt - 9000,
    5,
    {
      kind: "card",
      card: couldntFinishCard(
        `${REASONS.NOT_ENOUGH_FACTS_TO_ANSWER}Why did Tokyo's trolley workers strike in 1923?`
      ),
    },
    simonesSecondAngle(
      "Why did Tokyo's trolley workers strike in 1923?",
      "How long did the 1923 Tokyo trolley strike last?",
      "No usable sources found"
    )
  )
  startFlow("Deep-sea mining", loadedAt - 4500, 4, {
    kind: "card",
    card: couldntFinishCard(REASONS.SHOWN_INTERRUPTED),
  })
  startFlow("Tidal power in Wales", loadedAt - 6000, 5, {
    kind: "card",
    card: couldntFinishCard(REASONS.WENT_WRONG),
  })
  startFlow("Whale song dialects", loadedAt - 7500, 3, { kind: "unknown" })

  return {
    listBody: (now, url) => {
      const params = new URL(url).searchParams
      const status = params.get("status")
      const activeOnly = params.get("active") === "true"
      const live = flows
        .filter((flow) => flow.startedAt <= now)
        .map((flow) => {
          const typed = typedFlowItem(flow, now)
          return typed === null ? flowItem(flow, now) : applyOwnerChanges(typed)
        })
      // Newest first, like the API (ids sort by creation).
      const items = [...live, ...seededNow(now).map(applyOwnerChanges)]
        .filter((item) => status === null || item.status === status)
        .filter((item) => !activeOnly || hasWorkInProgress(item.card))
        .sort((a, b) => b.id.localeCompare(a.id))
      return { items, next_cursor: null }
    },
    makeVideo: (id, now) => {
      const item = seededNow(now).find((candidate) => candidate.id === id)
      const state = item?.card.state
      if (state !== "script_ready" && state !== "video_failed") return false
      videosStopped.delete(id)
      videosAskedAt.set(id, now)
      return true
    },
    stopVideo: (id, now) => {
      const item = seededNow(now).find((candidate) => candidate.id === id)
      const state = item?.card.state
      if (state !== "waiting_for_video" && state !== "making_video")
        return false
      videosAskedAt.delete(id)
      videosStopped.add(id)
      return true
    },
    topicOf: (id, now) =>
      allKnownCardsWithOwnerChanges(now).find(
        (candidate) => candidate.id === id
      )?.topic ?? "A sample topic",
    addTopic: (topic, now) =>
      startFlow(
        topic,
        now,
        TOTAL_STEPS,
        { kind: "card", card: readyCard(10) },
        mockAngleFor(topic)
      ),
    moveToIssues: (id, now) => {
      if (cardOf(id, now) === undefined) return undefined
      cardsMovedToIssues.add(id)
      return cardOf(id, now)
    },
    saveOwnerNote: (id, { text, addressed }, now) => {
      if (cardOf(id, now) === undefined) return undefined
      const trimmed = text.trim()
      ownerNotes.set(
        id,
        trimmed === ""
          ? { note: null, addressed: false }
          : { note: trimmed, addressed }
      )
      return cardOf(id, now)
    },
    briefBody: (id, now) => {
      const item = allKnownCardsWithOwnerChanges(now).find(
        (candidate) => candidate.id === id
      )
      if (item === undefined) return undefined
      if (item.card.state === "failed_checks") return failedChecksBrief(item)
      if (!hasPassedBrief(item.card.state)) return undefined
      const brief = mockBrief(item)
      // A made video's panel; mock mode has no file, so its player stays empty.
      if (item.card.state === "video_ready")
        return { ...brief, video: madeVideo() }
      if (item.card.state === "video_missing")
        return { ...brief, video: madeVideo({ filePresent: false }) }
      return brief
    },
  }
}

type MockOptions = {
  mode: string | null
  /** `?mockaccount=`: the state the Connected accounts page starts in. */
  account?: string | null
  loadedAt: number
  now: () => number
  /** How long Add topic takes to answer, so the sending spinner can be seen (browser only). */
  postDelayMs?: number
}

const FLAKY_DOWN_FROM_MS = 20_000
const FLAKY_DOWN_FOR_MS = 15_000

function rejection(
  topic: string
): { status: 400 | 503; body: ErrorOut } | null {
  const trimmed = topic.trim()
  const lower = trimmed.toLowerCase()
  if (trimmed.length < 1 || trimmed.length > 200 || lower.includes("reject"))
    return { status: 400, body: { error: API_ERRORS.TOPIC } }
  if (lower.includes("not running"))
    return { status: 503, body: { error: API_ERRORS.NOT_RUNNING } }
  if (lower.includes("shutdown"))
    return { status: 503, body: { error: API_ERRORS.SHUTTING_DOWN } }
  return null
}

function topicOf(body: unknown): string | null {
  if (typeof body !== "object" || body === null || !("topic" in body))
    return null
  return typeof body.topic === "string" ? body.topic : null
}

/** The note box's body, `{ text, addressed }`, or `null` when it isn't that shape. */
function noteOf(body: unknown): OwnerNote | null {
  if (
    typeof body !== "object" ||
    body === null ||
    !("text" in body) ||
    !("addressed" in body)
  )
    return null
  const { text, addressed } = body
  return typeof text === "string" && typeof addressed === "boolean"
    ? { text, addressed }
    : null
}

export function mockHandlers({
  mode,
  account = null,
  loadedAt,
  now,
  postDelayMs = 0,
}: MockOptions) {
  const isDown = () => {
    if (mode === "down") return true
    if (mode !== "flaky") return false
    const elapsed = now() - loadedAt
    return (
      elapsed >= FLAKY_DOWN_FROM_MS &&
      elapsed < FLAKY_DOWN_FROM_MS + FLAKY_DOWN_FOR_MS
    )
  }

  const accounts = createMockAccounts(account, isDown, loadedAt)
  const posts: ReturnType<typeof createMockPosts> = createMockPosts({
    youTubeConnection: accounts.youTubeConnection,
    isDown,
    now,
    topicOf: (id) => api.topicOf(id, now()),
  })
  const api = createMockApi(loadedAt, posts.isWritingPost, posts.deliveriesOf)
  return [
    ...accounts.handlers,
    ...posts.handlers,
    http.get("*/briefs", ({ request }) =>
      isDown()
        ? HttpResponse.error()
        : HttpResponse.json(api.listBody(now(), request.url))
    ),
    http.get("*/briefs/:id", ({ params }) => {
      if (isDown()) return HttpResponse.error()
      const brief = api.briefBody(
        typeof params.id === "string" ? params.id : "",
        now()
      )
      return brief === undefined
        ? HttpResponse.json({ error: "not found" }, { status: 404 })
        : HttpResponse.json(brief)
    }),
    http.post("*/briefs/:id/video", ({ params }) => {
      if (isDown()) return HttpResponse.error()
      const id = typeof params.id === "string" ? params.id : ""
      if (!api.makeVideo(id, now()))
        return HttpResponse.json(
          { error: "This brief has no ready script yet" },
          { status: 409 }
        )
      const accepted: MakeVideoResponse = { id, video_status: "waiting" }
      return HttpResponse.json(accepted, { status: 202 })
    }),
    http.post("*/briefs/:id/video/stop", ({ params }) => {
      if (isDown()) return HttpResponse.error()
      const id = typeof params.id === "string" ? params.id : ""
      if (!api.stopVideo(id, now()))
        return HttpResponse.json(
          { error: "This brief's video isn't waiting or being made" },
          { status: 409 }
        )
      const accepted: StopVideoResponse = { id, video_status: "failed" }
      return HttpResponse.json(accepted, { status: 202 })
    }),
    http.post("*/briefs/:id/move-to-issues", ({ params }) => {
      if (isDown()) return HttpResponse.error()
      const id = typeof params.id === "string" ? params.id : ""
      const card = api.moveToIssues(id, now())
      return card === undefined
        ? HttpResponse.json({ error: "brief not found" }, { status: 404 })
        : HttpResponse.json(card)
    }),
    http.put("*/briefs/:id/note", async ({ params, request }) => {
      if (isDown()) return HttpResponse.error()
      const id = typeof params.id === "string" ? params.id : ""
      const note = noteOf(await request.json().catch(() => null))
      if (note === null)
        return HttpResponse.json(
          { error: "send the note as text and addressed" },
          { status: 400 }
        )
      if (note.text.trim().length > OWNER_NOTE_MAX_CHARACTERS)
        return HttpResponse.json(
          {
            error: `note must be at most ${OWNER_NOTE_MAX_CHARACTERS} characters`,
          },
          { status: 400 }
        )
      const card = api.saveOwnerNote(id, note, now())
      return card === undefined
        ? HttpResponse.json({ error: "brief not found" }, { status: 404 })
        : HttpResponse.json(card)
    }),
    http.post("*/briefs", async ({ request }) => {
      if (postDelayMs > 0) await delay(postDelayMs)
      if (isDown()) return HttpResponse.error()
      const topic = topicOf(await request.json().catch(() => null))
      // The API answers any unusable body with the same 400 (`_on_validation_error`).
      if (topic === null)
        return HttpResponse.json({ error: API_ERRORS.TOPIC }, { status: 400 })
      if (topic.toLowerCase().includes("unreachable"))
        return HttpResponse.error()
      const refused = rejection(topic)
      if (refused !== null)
        return HttpResponse.json(refused.body, { status: refused.status })
      const accepted: CreateBriefResponse = {
        id: api.addTopic(topic.trim(), now()),
        status: "running",
      }
      return HttpResponse.json(accepted, { status: 202 })
    }),
  ]
}
