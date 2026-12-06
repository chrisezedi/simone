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
  writing_script: {
    tone: "orange",
    icon: "spinner",
    word: "Writing script…",
    spoken: "writing the script",
  },
  script_failed: {
    tone: "grey",
    icon: "warning",
    word: "Couldn't write the script",
    spoken: "couldn't write the script",
  },
  script_ready: {
    tone: "green",
    icon: "check",
    word: "Script ready",
    spoken: "script ready",
  },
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
  script_ready: true,
}

/** The states whose brief passed: the brief stays readable in every one of them. */
const PASSED_BRIEF_STATES: ReadonlySet<string> = new Set<CardState>([
  "ready",
  "writing_script",
  "script_failed",
  "script_ready",
])

/** The states with work in progress, which the board polls (`GET /briefs?active=true`). */
const ACTIVE_STATES: ReadonlySet<string> = new Set<CardState>([
  "running",
  "writing_script",
])

// The API's JSON isn't validated when it arrives, so a value outside the generated unions (an old
// tab during an upgrade) can reach the board. These guards check the real value.
export function isCardState(value: string): value is CardState {
  return Object.hasOwn(STATE_DISPLAY, value)
}

export function isCardColumn(value: string): value is CardColumn {
  return Object.hasOwn(COLUMNS, value)
}

/** The card's brief passed its checks (a ready brief, and every state after it). */
export function hasPassedBrief(state: string): boolean {
  return PASSED_BRIEF_STATES.has(state)
}

/** Something is in progress on the card: research running, or a script being written. */
export function isActiveState(state: string): boolean {
  return ACTIVE_STATES.has(state)
}

export type ScriptAction = "Write script" | "Retry"

/** The card's script button: Write script on a ready brief, Retry on a failed script. */
export function scriptActionFor(state: string): ScriptAction | null {
  if (state === "ready") return "Write script"
  if (state === "script_failed") return "Retry"
  return null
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

/** The header's plain-words summary, e.g. "2 researching, 1 brief ready, 1 script ready". */
export function boardSummary(
  researching: number,
  briefsReady: number,
  scriptsReady: number
): string {
  if (researching === 0 && briefsReady === 0 && scriptsReady === 0)
    return "Nothing on the board yet"
  const briefs =
    briefsReady === 1 ? "1 brief ready" : `${briefsReady} briefs ready`
  const scripts =
    scriptsReady === 1 ? "1 script ready" : `${scriptsReady} scripts ready`
  return `${researching} researching, ${briefs}, ${scripts}`
}

/** Who asked the question a brief answers, as the API names them. */
export type AngleSource = "owner" | "simone"

/**
 * The label for the question a brief answers: the owner's own words, or the angle Simone chose
 * from a quick scan, marked "(2nd try)" when her first angle came up short and this is her second
 * (`attempt` 2). Old briefs (made before angle first) have no question and no label.
 */
export function angleLabel(
  source: AngleSource,
  attempt: number | null
): string {
  if (source === "owner") return "Your question"
  return attempt === 2 ? "Simone's angle (2nd try)" : "Simone's angle"
}

/** The question and its label, or `null` when the brief has none (an old brief). */
export function angleShown(
  question: string | null,
  source: AngleSource | null,
  attempt: number | null
): { label: string; question: string } | null {
  if (question === null || source === null) return null
  return { label: angleLabel(source, attempt), question }
}

/**
 * After Simone's second try: "First angle: <question> <why it didn't work>", shown under the
 * current question in the panel; `null` on a first try or an old brief. A question already ends
 * with "?", so no full stop is added after it (only after one that doesn't end in punctuation).
 */
export function firstAngleLine(
  firstQuestion: string | null,
  firstFailure: string | null
): string | null {
  if (firstQuestion === null || firstFailure === null) return null
  const endsSentence = /[?.!]$/.test(firstQuestion)
  return `First angle: ${firstQuestion}${endsSentence ? "" : "."} ${firstFailure}`
}
