import type { CardOut, CardStep } from "@/api/generated"

/**
 * The one place a card's state becomes a tone, an icon and words (spec, "State mapping, in one
 * place"); StateBadge.tsx gives each tone its colour. The backend decides every state (ADR 0013); nothing here works one out.
 */

export type CardState = CardOut["state"]
export type CardColumn = CardOut["column"]

/**
 * What a state's colour says. "failed" is only for research that failed its checks; work that
 * couldn't finish (research, a script, a video) is "neutral".
 */
export type Tone = "working" | "failed" | "neutral" | "good"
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
    tone: "working",
    icon: "spinner",
    word: "Running",
    spoken: "running",
  },
  failed_checks: {
    tone: "failed",
    icon: "cross",
    word: "Failed checks",
    spoken: "failed checks",
  },
  couldnt_finish: {
    tone: "neutral",
    icon: "warning",
    word: "Couldn't finish",
    spoken: "couldn't finish",
  },
  ready: { tone: "good", icon: "check", word: "Ready", spoken: "ready" },
  writing_script: {
    tone: "working",
    icon: "spinner",
    word: "Writing script…",
    spoken: "writing the script",
  },
  script_failed: {
    tone: "neutral",
    icon: "warning",
    word: "Couldn't write the script",
    spoken: "couldn't write the script",
  },
  script_ready: {
    tone: "good",
    icon: "check",
    word: "Script ready",
    spoken: "script ready",
  },
  waiting_for_video: {
    tone: "working",
    icon: "spinner",
    word: "Waiting for another video…",
    spoken: "waiting for another video",
  },
  making_video: {
    tone: "working",
    icon: "spinner",
    word: "Making video",
    spoken: "making the video",
  },
  stopping_video: {
    tone: "working",
    icon: "spinner",
    word: "Stopping…",
    spoken: "stopping the video",
  },
  video_failed: {
    tone: "neutral",
    icon: "warning",
    word: "Video failed",
    spoken: "video failed",
  },
  video_ready: {
    tone: "good",
    icon: "check",
    word: "Video ready",
    spoken: "video ready",
  },
  video_missing: {
    tone: "neutral",
    icon: "warning",
    word: "Video file missing",
    spoken: "video file missing",
  },
}

export const UNKNOWN_DISPLAY: StateDisplay = {
  tone: "neutral",
  icon: "question",
  word: "Unknown status",
  spoken: "unknown status",
}

const COLUMNS: Record<CardColumn, true> = {
  researching: true,
  brief_ready: true,
  script_ready: true,
  video_ready: true,
  published: true,
  issues: true,
}

/** The states whose brief passed: the brief stays readable in every one of them. */
const PASSED_BRIEF_STATES: ReadonlySet<string> = new Set<CardState>([
  "ready",
  "writing_script",
  "script_failed",
  "script_ready",
  "waiting_for_video",
  "making_video",
  "stopping_video",
  "video_failed",
  "video_ready",
  "video_missing",
])

/** The states with work in progress, which the board polls (`GET /briefs?active=true`). */
const ACTIVE_STATES: ReadonlySet<string> = new Set<CardState>([
  "running",
  "writing_script",
  "waiting_for_video",
  "making_video",
  "stopping_video",
])

/** Research and script writing share the server's run slots; videos have a lane of their own. */
const RESEARCH_SLOT_STATES: ReadonlySet<string> = new Set<CardState>([
  "running",
  "writing_script",
])

/** The states whose card shows a step: research running, or a video being made. */
const STEP_STATES: ReadonlySet<string> = new Set<CardState>([
  "running",
  "making_video",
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

/** Something is in progress on the card: research, a script, or a video waiting or being made. */
export function isActiveState(state: string): boolean {
  return ACTIVE_STATES.has(state)
}

/**
 * Work is going on for the card: its state is active, or its finished video's post is being
 * written or is on its way to an account (that card's state stays "Video ready"). The board polls these cards.
 */
export function hasWorkInProgress(card: {
  state: string
  is_writing_post?: boolean
  deliveries?: ReadonlyArray<{ status: string }>
}): boolean {
  return (
    isActiveState(card.state) ||
    card.is_writing_post === true ||
    (card.deliveries ?? []).some((delivery) => delivery.status === "posting")
  )
}

/** The card is using one of the server's research and script slots (Add topic's "N running"). */
export function takesAResearchSlot(state: string): boolean {
  return RESEARCH_SLOT_STATES.has(state)
}

/** The card shows its progress as a step: "Step 4 of 7: Finding pictures". */
export function showsSteps(state: string): boolean {
  return STEP_STATES.has(state)
}

/**
 * Research cards that didn't pass (Failed checks, Couldn't finish) offer Retry: research the same
 * topic again; the new run's card takes this one's place. (Not the script or video Retry, which
 * redo only that step.)
 */
export function offersRetryResearch(state: string): boolean {
  return state === "failed_checks" || state === "couldnt_finish"
}

export type ScriptAction = "Write script" | "Retry"

/** The card's script button: Write script on a ready brief, Retry on a failed script. */
export function scriptActionFor(state: string): ScriptAction | null {
  if (state === "ready") return "Write script"
  if (state === "script_failed") return "Retry"
  return null
}

export type VideoAction = "Make video" | "Retry (allows $4 more)"

/**
 * The card's video button: Make video on a script-ready card with no video yet, and Retry on a
 * failed or stopped video (it continues where it stopped, allowing $4 more).
 */
export function videoActionFor(state: string): VideoAction | null {
  if (state === "script_ready") return "Make video"
  if (state === "video_failed") return "Retry (allows $4 more)"
  return null
}

export type StopAction = "Stop"

/** The card's Stop button, while its video waits or is being made (not once Stop was pressed). */
export function stopActionFor(state: string): StopAction | null {
  return state === "waiting_for_video" || state === "making_video"
    ? "Stop"
    : null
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
  if (showsSteps(state) && step !== null)
    return `Step ${step.number} of ${step.total}: ${step.label}`
  if (state === "running") return "Waiting to start"
  return displayFor(state).word
}

/**
 * A card's name for screen readers: its topic and state, and the step while it runs or its video
 * is made, e.g. "Octopus brains: running, step 3 of 10, Extracting claims".
 */
export function cardLabel(topic: string, { state, step }: BadgeInput): string {
  const spoken = displayFor(state).spoken
  if (showsSteps(state) && step !== null)
    return `${topic}: ${spoken}, step ${step.number} of ${step.total}, ${step.label}`
  if (state === "running") return `${topic}: ${spoken}, waiting to start`
  return `${topic}: ${spoken}`
}

/**
 * The Issues filter: research that failed goes to Issues by itself, so its two kinds of failure
 * can be picked out there. Cards the owner moved to Issues in another state only show under All.
 */
export type IssuesFilter = "all" | "failed_checks" | "couldnt_finish"

export const ISSUES_FILTERS: ReadonlyArray<{
  value: IssuesFilter
  label: string
}> = [
  { value: "all", label: "All" },
  { value: "failed_checks", label: "Failed checks" },
  { value: "couldnt_finish", label: "Couldn't finish" },
]

export function isIssuesFilter(value: string): value is IssuesFilter {
  return ISSUES_FILTERS.some((filter) => filter.value === value)
}

export function passesIssuesFilter(
  state: string,
  filter: IssuesFilter
): boolean {
  return filter === "all" || state === filter
}

/** The heading over the owner's note on a card; `null` when the card has no note. */
export function noteHeading(card: {
  note?: string | null
  note_addressed?: boolean
}): string | null {
  if (card.note === undefined || card.note === null || card.note === "")
    return null
  return card.note_addressed === true ? "Your note, addressed" : "Your note"
}

/** Every card can be moved to Issues, except one already there. */
export function offersMoveToIssues(card: { in_issues?: boolean }): boolean {
  return card.in_issues !== true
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

function sameWords(one: string, other: string): boolean {
  return one.trim().toLowerCase() === other.trim().toLowerCase()
}

/**
 * The question a card shows under its topic: `null` when it only repeats the topic, or when the
 * card's reason already names it. The label shows only on Simone's second try (the panel always
 * says who asked).
 */
export function questionOnCard(
  topic: string,
  card: Pick<
    CardOut,
    "angle_question" | "angle_source" | "angle_attempt" | "reason"
  >
): { label: string | null; question: string } | null {
  // The API's JSON isn't validated, so a card from another version may lack these fields.
  const angle = angleShown(
    card.angle_question ?? null,
    card.angle_source ?? null,
    card.angle_attempt ?? null
  )
  if (angle === null || sameWords(angle.question, topic)) return null
  if (card.reason?.includes(angle.question) === true) return null
  const isSecondTry = card.angle_source === "simone" && card.angle_attempt === 2
  return { label: isSecondTry ? angle.label : null, question: angle.question }
}

/** The video is finished and waits for the owner to post it. */
export function isReadyToPost(card: {
  column: string
  state: string
  is_writing_post?: boolean
  deliveries?: ReadonlyArray<{ status: string }>
}): boolean {
  return (
    card.column === "video_ready" &&
    card.state === "video_ready" &&
    !hasWorkInProgress(card)
  )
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
