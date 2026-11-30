import type { BriefListOut, BriefSummaryOut, CardOut } from "@/api/generated"

/**
 * The plain-words reasons the backend writes on a card, copied from `src/simone/api/card.py`
 * (the constants of the same names). The board never makes these up: they only feed mock mode
 * and the tests. If card.py changes a reason, change it here too.
 */
export const REASONS = {
  NOT_ENOUGH_SOURCES: "Not enough usable sources found",
  NOT_ENOUGH_FACTS: "Not enough facts found",
  FACTS_FAILED: "Too many facts failed fact-checking",
  FACT_CHECK_UNAVAILABLE: "Fact-checking was unavailable",
  SHOWN_INTERRUPTED: "Interrupted",
  FAILED_FORMAT: "Failed the format check",
  WENT_WRONG: "Something went wrong",
  RETIRED: "Retired: made before fact-checking existed",
}

/**
 * The API's own words when it refuses a topic, copied from the backend: `TOPIC_ERROR` in
 * `src/simone/api/models.py` (400) and the two 503s in `src/simone/api/app.py`. If they change
 * there, change them here too.
 */
export const API_ERRORS = {
  TOPIC: "topic must be 1–200 characters",
  NOT_RUNNING: "server is not running",
  SHUTTING_DOWN: "server is shutting down",
}

/** The 8 board steps, from `src/simone/pipeline/steps.py` (BOARD_STEPS). */
export const STEP_LABELS: readonly string[] = [
  "Planning",
  "Searching sources",
  "Extracting claims",
  "Cross-checking",
  "Writing brief",
  "Reviewing draft",
  "Checking format",
  "Judging facts",
]

export const TOTAL_STEPS = STEP_LABELS.length

export function stepCard(number: number): CardOut["step"] {
  const label = STEP_LABELS[number - 1]
  return label === undefined ? null : { number, total: TOTAL_STEPS, label }
}

export function runningCard(step: number | null): CardOut {
  return {
    column: "researching",
    state: "running",
    step: step === null ? null : stepCard(step),
    reason: null,
    fact_count: null,
  }
}

export function readyCard(factCount: number): CardOut {
  return {
    column: "brief_ready",
    state: "ready",
    step: null,
    reason: null,
    fact_count: factCount,
  }
}

export function failedChecksCard(
  reason: string,
  factCount: number | null
): CardOut {
  return {
    column: "researching",
    state: "failed_checks",
    step: null,
    reason,
    fact_count: factCount,
  }
}

export function couldntFinishCard(reason: string): CardOut {
  return {
    column: "researching",
    state: "couldnt_finish",
    step: null,
    reason,
    fact_count: null,
  }
}

const STATUS_FOR_STATE: Record<CardOut["state"], BriefSummaryOut["status"]> = {
  running: "running",
  ready: "complete",
  failed_checks: "complete",
  couldnt_finish: "error",
}

type ItemInput = {
  id: string
  topic: string
  card: CardOut
  /** When the topic was added; defaults to now. */
  createdAt?: Date
  finishedAt?: Date | null
}

/**
 * A list item as `GET /briefs` serves it. Only `card`, `id`, `topic` and the times matter to the
 * board; the other fields are filled in plausibly so the shape matches the generated type.
 */
export function briefItem({
  id,
  topic,
  card,
  createdAt,
  finishedAt,
}: ItemInput): BriefSummaryOut {
  const created = (createdAt ?? new Date()).toISOString()
  const finished =
    finishedAt === undefined || finishedAt === null
      ? null
      : finishedAt.toISOString()
  return {
    id,
    topic,
    topic_type: "evergreen",
    status: STATUS_FOR_STATE[card.state],
    passed: card.state === "running" ? null : card.state === "ready",
    error_detail: null,
    schema_version: 1,
    rulebook_version: 1,
    created_at: created,
    updated_at: finished ?? created,
    finished_at: finished,
    facts_judged: card.state === "ready",
    judged_with: null,
    card,
  }
}

export function briefList(
  items: BriefSummaryOut[],
  nextCursor: string | null = null
): BriefListOut {
  return { items, next_cursor: nextCursor }
}
