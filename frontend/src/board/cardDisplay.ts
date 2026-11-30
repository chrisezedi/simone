import type { CardOut, CardStep } from "@/api/generated"

/**
 * The one place a card's state becomes a colour, an icon and words (spec, "State mapping, in one
 * place"). The backend decides every state (ADR 0013); nothing here works one out.
 */

export type CardState = CardOut["state"]
export type CardColumn = CardOut["column"]

export type Tone = "orange" | "red" | "grey" | "green"
export type IconName = "spinner" | "cross" | "warning" | "check" | "question"

export type StateDisplay = {
  tone: Tone
  icon: IconName
  /** The badge word; a running card shows its step instead (see `badgeText`). */
  word: string
  /** What a screen reader hears for the state (see `cardLabel`). */
  spoken: string
}

// Keyed by the generated state union: a state the backend adds is a compile error here until it
// has a row.
const STATE_DISPLAY: Record<CardState, StateDisplay> = {
  running: {
    tone: "orange",
    icon: "spinner",
    word: "Running",
    spoken: "running",
  },
  failed_checks: {
    tone: "red",
    icon: "cross",
    word: "Failed checks",
    spoken: "failed checks",
  },
  couldnt_finish: {
    tone: "grey",
    icon: "warning",
    word: "Couldn't finish",
    spoken: "couldn't finish",
  },
  ready: { tone: "green", icon: "check", word: "Ready", spoken: "ready" },
}

export const UNKNOWN_DISPLAY: StateDisplay = {
  tone: "grey",
  icon: "question",
  word: "Unknown status",
  spoken: "unknown status",
}

const COLUMNS: Record<CardColumn, true> = {
  researching: true,
  brief_ready: true,
}

// The API's JSON isn't validated when it arrives, so a value outside the generated unions (an old
// tab during an upgrade) can reach the board. These guards check the real value.
export function isCardState(value: string): value is CardState {
  return Object.hasOwn(STATE_DISPLAY, value)
}

export function isCardColumn(value: string): value is CardColumn {
  return Object.hasOwn(COLUMNS, value)
}

export function displayFor(state: string): StateDisplay {
  return isCardState(state) ? STATE_DISPLAY[state] : UNKNOWN_DISPLAY
}

/** The column a card shows in: an unknown column, or an unknown state, goes to Researching. */
export function columnFor(column: string, state: string): CardColumn {
  return isCardColumn(column) && isCardState(state) ? column : "researching"
}

type BadgeInput = { state: string; step: CardStep | null }

export function badgeText({ state, step }: BadgeInput): string {
  if (state === "running") {
    return step === null
      ? "Waiting to start"
      : `Step ${step.number} of ${step.total}: ${step.label}`
  }
  return displayFor(state).word
}

/**
 * A card's name for screen readers: its topic and state, and the step while it runs, e.g.
 * "Octopus brains: running, step 3 of 8, Extracting claims".
 */
export function cardLabel(topic: string, { state, step }: BadgeInput): string {
  const spoken = displayFor(state).spoken
  if (state !== "running") return `${topic}: ${spoken}`
  return step === null
    ? `${topic}: ${spoken}, waiting to start`
    : `${topic}: ${spoken}, step ${step.number} of ${step.total}, ${step.label}`
}

/** The Researching filter. Unknown cards only show under All. */
export type ResearchingFilter =
  "all" | "running" | "failed_checks" | "couldnt_finish"

export const RESEARCHING_FILTERS: ReadonlyArray<{
  value: ResearchingFilter
  label: string
}> = [
  { value: "all", label: "All" },
  { value: "running", label: "Running" },
  { value: "failed_checks", label: "Failed checks" },
  { value: "couldnt_finish", label: "Couldn't finish" },
]

export function isResearchingFilter(value: string): value is ResearchingFilter {
  return RESEARCHING_FILTERS.some((filter) => filter.value === value)
}

export function passesFilter(
  state: string,
  filter: ResearchingFilter
): boolean {
  return filter === "all" || state === filter
}

/** The header's plain-words summary, e.g. "2 researching, 1 brief ready". */
export function boardSummary(researching: number, briefsReady: number): string {
  if (researching === 0 && briefsReady === 0) return "Nothing on the board yet"
  const ready =
    briefsReady === 1 ? "1 brief ready" : `${briefsReady} briefs ready`
  return `${researching} researching, ${ready}`
}
