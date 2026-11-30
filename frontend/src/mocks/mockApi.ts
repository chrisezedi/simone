import { delay, http, HttpResponse, type JsonBodyType } from "msw"

import type {
  BriefSummaryOut,
  CardOut,
  CreateBriefResponse,
  ErrorOut,
} from "@/api/generated"

import {
  API_ERRORS,
  REASONS,
  briefItem,
  couldntFinishCard,
  failedChecksCard,
  readyCard,
  runningCard,
  TOTAL_STEPS,
} from "./fixtures"

/**
 * Mock mode's fake API (ADR 0017): scripted flows that move through the steps on a timer, so
 * every state can be seen without the backend or any paid call. Reload the page to replay.
 *
 * - `?mock=down`: the API is down from the start (first-load offline).
 * - `?mock=flaky`: the API goes down 20 s after load for 15 s (connection lost, then back).
 * - Add topic: a topic containing "reject" is refused with 400 (as is one over 200 characters),
 *   "not running" or "shutdown" with the API's two 503s, and "unreachable" gets no answer at all;
 *   any other topic starts a normal run. The refusal words are the backend's own (`API_ERRORS`).
 */

const WAIT_MS = 3000 // "Waiting to start" before step 1
const STEP_MS = 4000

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

function flowItem(flow: Flow, now: number): BriefSummaryOut | RawItem {
  const elapsed = now - flow.startedAt
  const createdAt = new Date(flow.startedAt)
  const base = { id: flow.id, topic: flow.topic, createdAt }
  if (elapsed < WAIT_MS) return briefItem({ ...base, card: runningCard(null) })
  const step = Math.floor((elapsed - WAIT_MS) / STEP_MS) + 1
  if (step <= flow.lastStep)
    return briefItem({ ...base, card: runningCard(step) })

  const finishedAt = new Date(
    flow.startedAt + WAIT_MS + flow.lastStep * STEP_MS
  )
  if (flow.ending.kind === "card")
    return briefItem({ ...base, card: flow.ending.card, finishedAt })
  const typed = briefItem({ ...base, card: readyCard(0), finishedAt })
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

export type MockApi = {
  /** `GET /briefs`; `status` is the `?status=` filter, as the API applies it. */
  listBody: (now: number, status: string | null) => JsonBodyType
  addTopic: (topic: string, now: number) => string
}

export function createMockApi(loadedAt: number): MockApi {
  let nextId = 100
  const newId = () => `b_mock_${String(nextId++).padStart(4, "0")}`
  const flows: Flow[] = []
  const startFlow = (
    topic: string,
    startedAt: number,
    lastStep: number,
    ending: Ending
  ) => {
    const id = newId()
    flows.push({ id, topic, startedAt, lastStep, ending })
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
      card: readyCard(14),
      createdAt: new Date(old + 2 * 60 * 60_000),
      finishedAt: new Date(old + 2 * 60 * 60_000 + 4 * 60_000),
    }),
  ]

  // Staggered so they don't all move at once. All are already under way when the page loads: the
  // board only learns of a new topic from the full list (on open, focus, or after Add topic), as
  // with the real API, where topics are only added through the board.
  startFlow("How bees choose a new home", loadedAt, TOTAL_STEPS, {
    kind: "card",
    card: readyCard(12),
  })
  startFlow("The history of the paperclip", loadedAt - 1500, TOTAL_STEPS, {
    kind: "card",
    card: failedChecksCard(REASONS.FACTS_FAILED, 6),
  })
  startFlow("Lost cities of the Kalahari", loadedAt - 3000, 2, {
    kind: "card",
    card: couldntFinishCard(REASONS.NOT_ENOUGH_SOURCES),
  })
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
    listBody: (now, status) => {
      const live = flows
        .filter((flow) => flow.startedAt <= now)
        .map((flow) => flowItem(flow, now))
      // Newest first, like the API (ids sort by creation).
      const items = [...live, ...seeded]
        .filter((item) => status === null || item.status === status)
        .sort((a, b) => b.id.localeCompare(a.id))
      return { items, next_cursor: null }
    },
    addTopic: (topic, now) =>
      startFlow(topic, now, TOTAL_STEPS, { kind: "card", card: readyCard(10) }),
  }
}

type MockOptions = {
  mode: string | null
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

export function mockHandlers({
  mode,
  loadedAt,
  now,
  postDelayMs = 0,
}: MockOptions) {
  const api = createMockApi(loadedAt)
  const isDown = () => {
    if (mode === "down") return true
    if (mode !== "flaky") return false
    const elapsed = now() - loadedAt
    return (
      elapsed >= FLAKY_DOWN_FROM_MS &&
      elapsed < FLAKY_DOWN_FROM_MS + FLAKY_DOWN_FOR_MS
    )
  }

  return [
    http.get("*/briefs", ({ request }) =>
      isDown()
        ? HttpResponse.error()
        : HttpResponse.json(
            api.listBody(now(), new URL(request.url).searchParams.get("status"))
          )
    ),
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
