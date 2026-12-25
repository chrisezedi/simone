import type {
  BriefDocOut,
  BriefListOut,
  BriefOut,
  BriefSummaryOut,
  CardOut,
  CardStep,
  RemovedFactOut,
  CardDeliveryOut,
  ConnectedAccountsOut,
  InstagramAccountOut,
  PostAccountOut,
  PostOut,
  ScriptOut,
  VideoOut,
  YouTubeAccountOut,
} from "@/api/generated"
import { hasPassedBrief } from "@/board/cardDisplay"

/**
 * The plain-words reasons the backend writes on a card, copied from `src/simone/api/card.py`
 * (the constants of the same names). The board never makes these up: they only feed mock mode
 * and the tests. If card.py changes a reason, change it here too.
 */
export const REASONS = {
  NOT_ENOUGH_SOURCES: "Not enough usable sources found",
  NOT_ENOUGH_FACTS: "Not enough facts found",
  /** Followed by the question (or, when the quick scan found nothing, the topic). */
  NOT_ENOUGH_SOURCES_FOR: "Not enough usable sources for: ",
  /** Followed by the question. */
  NOT_ENOUGH_FACTS_TO_ANSWER: "Not enough facts to answer: ",
  /** Followed by ": " and the question. */
  MAIN_ANSWER_FAILED: "The main answer didn't hold up",
  FACTS_FAILED: "Too few facts passed fact-checking (8 needed)",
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

/** The 10 board steps, from `src/agents/research/pipeline/steps.py` (BOARD_STEPS). */
export const STEP_LABELS: readonly string[] = [
  "Planning",
  "Searching sources",
  "Extracting claims",
  "Researching the answer",
  "Choosing the main answer",
  "Cross-checking",
  "Writing brief",
  "Reviewing draft",
  "Checking format",
  "Judging facts",
]

export const TOTAL_STEPS = STEP_LABELS.length

/**
 * The question a brief answers, who asked it and which try it is, plus (after Simone's second
 * try) her first question and why it didn't work, as the API serves them on a card.
 */
export type AngleOnCard = Pick<
  CardOut,
  | "angle_question"
  | "angle_source"
  | "angle_attempt"
  | "first_angle_question"
  | "first_angle_failure"
>

/** The question and who asked it, as a brief document carries them. */
export type QuestionOnBrief = Pick<
  BriefDocOut,
  "angle_question" | "angle_source"
>

/** An old brief (made before angle first) has no question. */
export const NO_ANGLE: AngleOnCard = {
  angle_question: null,
  angle_source: null,
  angle_attempt: null,
  first_angle_question: null,
  first_angle_failure: null,
}

/** The owner's own question: shown as "Your question". */
export function ownerQuestion(question: string): AngleOnCard {
  return {
    ...NO_ANGLE,
    angle_question: question,
    angle_source: "owner",
    angle_attempt: 1,
  }
}

/** The question Simone chose from a quick scan: shown as "Simone's angle". */
export function simonesAngle(question: string): AngleOnCard {
  return {
    ...NO_ANGLE,
    angle_question: question,
    angle_source: "simone",
    angle_attempt: 1,
  }
}

/**
 * Simone's second try, after her first angle came up short: shown as "Simone's angle (2nd try)",
 * with the first question and why it didn't work (e.g. "Not enough facts found") in the panel.
 */
export function simonesSecondAngle(
  question: string,
  firstQuestion: string,
  firstFailure: string
): AngleOnCard {
  return {
    angle_question: question,
    angle_source: "simone",
    angle_attempt: 2,
    first_angle_question: firstQuestion,
    first_angle_failure: firstFailure,
  }
}

export function stepCard(number: number): CardOut["step"] {
  const label = STEP_LABELS[number - 1]
  return label === undefined ? null : { number, total: TOTAL_STEPS, label }
}

export function runningCard(
  step: number | null,
  angle: AngleOnCard = NO_ANGLE
): CardOut {
  return {
    column: "researching",
    state: "running",
    step: step === null ? null : stepCard(step),
    reason: null,
    fact_count: null,
    ...angle,
  }
}

export function readyCard(
  factCount: number,
  angle: AngleOnCard = NO_ANGLE
): CardOut {
  return {
    column: "brief_ready",
    state: "ready",
    step: null,
    reason: null,
    fact_count: factCount,
    ...angle,
  }
}

/** A passed brief whose script is being written (still in Brief ready). */
export function writingScriptCard(
  factCount: number,
  angle: AngleOnCard = NO_ANGLE
): CardOut {
  return {
    column: "brief_ready",
    state: "writing_script",
    step: null,
    reason: null,
    fact_count: factCount,
    ...angle,
  }
}

/** A passed brief whose script failed, with the backend's plain reason. */
export function scriptFailedCard(
  reason: string,
  factCount: number,
  angle: AngleOnCard = NO_ANGLE
): CardOut {
  return {
    column: "brief_ready",
    state: "script_failed",
    step: null,
    reason,
    fact_count: factCount,
    ...angle,
  }
}

export function scriptReadyCard(
  factCount: number,
  angle: AngleOnCard = NO_ANGLE
): CardOut {
  return {
    column: "script_ready",
    state: "script_ready",
    step: null,
    reason: null,
    fact_count: factCount,
    ...angle,
  }
}

export function failedChecksCard(
  reason: string,
  factCount: number | null,
  angle: AngleOnCard = NO_ANGLE
): CardOut {
  return {
    column: "issues",
    in_issues: true,
    state: "failed_checks",
    step: null,
    reason,
    fact_count: factCount,
    ...angle,
  }
}

export function couldntFinishCard(
  reason: string,
  angle: AngleOnCard = NO_ANGLE
): CardOut {
  return {
    column: "issues",
    in_issues: true,
    state: "couldnt_finish",
    step: null,
    reason,
    fact_count: null,
    ...angle,
  }
}

/** "Step 4 of 7: Finding pictures": an editorial video's step, as the API sends it. */
export function videoStep(number: number, label: string): CardStep {
  return { number, total: 7, label }
}

/** A script-ready card whose video waits, is being made or failed (still in Script ready). */
export function videoInScriptReadyCard(
  state:
    "waiting_for_video" | "making_video" | "stopping_video" | "video_failed",
  factCount: number,
  {
    step = null,
    reason = null,
  }: { step?: CardStep | null; reason?: string | null } = {},
  angle: AngleOnCard = NO_ANGLE
): CardOut {
  return {
    column: "script_ready",
    state,
    step,
    reason,
    fact_count: factCount,
    ...angle,
  }
}

/** A card whose video is made: ready, or `video_missing` when its file was moved or deleted. */
export function videoReadyCard(
  factCount: number,
  state: "video_ready" | "video_missing" = "video_ready",
  angle: AngleOnCard = NO_ANGLE
): CardOut {
  return {
    column: "video_ready",
    state,
    step: null,
    reason: null,
    fact_count: factCount,
    ...angle,
  }
}

/** The YouTube address of a posted sample video. */
export const SAMPLE_YOUTUBE_ADDRESS =
  "https://www.youtube.com/watch?v=sample12345"

/** The Instagram address of a posted sample video. */
export const SAMPLE_INSTAGRAM_ADDRESS =
  "https://www.instagram.com/reel/sample12345/"

/** The video on one platform, as the card holds it: posted to YouTube unless told otherwise. */
export function cardDelivery(
  overrides: Partial<CardDeliveryOut> = {}
): CardDeliveryOut {
  return {
    platform: "youtube",
    status: "posted",
    address: SAMPLE_YOUTUBE_ADDRESS,
    failure_reason: null,
    ...overrides,
  }
}

/**
 * A card whose video was posted to YouTube: it shows under Published, with its link. Its state
 * stays `video_ready` (or `video_missing` once the file was moved or deleted).
 */
export function publishedCard(
  factCount: number,
  state: "video_ready" | "video_missing" = "video_ready"
): CardOut {
  return {
    ...videoReadyCard(factCount, state),
    column: "published",
    deliveries: [cardDelivery()],
  }
}

/** The same card after Move to Issues: the server puts it under Issues, whatever its state. */
export function movedToIssues(card: CardOut): CardOut {
  return { ...card, column: "issues", in_issues: true }
}

/** The same card carrying the owner's note, ticked Addressed or not. */
export function withOwnerNote(
  card: CardOut,
  note: string,
  addressed: boolean = false
): CardOut {
  return { ...card, note, note_addressed: addressed }
}

/** A made video (an old 3D row) as `GET /briefs/{id}` serves it; `filePresent: false` once moved or deleted. */
export function madeVideo({
  filePresent = true,
  fileState = filePresent ? "ready" : "missing",
  canShowInFolder = true,
}: {
  filePresent?: boolean
  /** Wins over `filePresent`: "cannot_open" is a file the server isn't allowed to read. */
  fileState?: VideoOut["file_state"]
  canShowInFolder?: boolean
} = {}): VideoOut {
  return {
    status: "ready",
    style: "3d",
    step: null,
    chapters_done: 6,
    chapter_count: 6,
    failed_step: null,
    reason: null,
    video_path:
      "/Users/owner/Library/Application Support/Simone/videos/2026-12-06 How a piston engine works/How a piston engine works.mp4",
    file_present: fileState === "ready",
    file_state: fileState,
    cost_usd: 1.3,
    cost_anthropic_usd: 1.2,
    cost_openrouter_usd: 0.1,
    cost_limit_usd: 3,
    notes: ["No free photo of Nikolaus Otto; shown as a stand-in"],
    part_names: ["Piston", "Connecting rod", "Crankshaft"],
    credits: [
      {
        text: "Nikolaus Otto: “Nikolaus August Otto” by Unknown author, Public domain",
        source_url:
          "https://commons.wikimedia.org/wiki/File:Nikolaus_August_Otto.jpg",
        licence_url: null,
      },
      {
        text: "AI narration (Qwen3 TTS)",
        source_url: null,
        licence_url: null,
      },
    ],
    can_show_in_folder: canShowInFolder,
  }
}

/** The failure reasons a video job writes, copied from `src/simone/video/board_video_job.py`. */
export const VIDEO_REASONS = {
  INTERRUPTED: "Interrupted",
  STOPPED: "Video stopped",
  COST_LIMIT: "Cost limit reached ($3.02 spent)",
}

const STATUS_FOR_STATE: Record<CardOut["state"], BriefSummaryOut["status"]> = {
  running: "running",
  ready: "complete",
  failed_checks: "complete",
  couldnt_finish: "error",
  writing_script: "complete",
  script_failed: "complete",
  script_ready: "complete",
  waiting_for_video: "complete",
  making_video: "complete",
  stopping_video: "complete",
  video_failed: "complete",
  video_ready: "complete",
  video_missing: "complete",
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
    passed: card.state === "running" ? null : hasPassedBrief(card.state),
    error_detail: null,
    schema_version: 1,
    rulebook_version: 1,
    created_at: created,
    updated_at: finished ?? created,
    finished_at: finished,
    facts_judged: hasPassedBrief(card.state),
    judged_with: null,
    angle_question: card.angle_question,
    angle_source: card.angle_source,
    angle_attempt: card.angle_attempt,
    first_angle_question: card.first_angle_question,
    first_angle_failure: card.first_angle_failure,
    card,
  }
}

export function briefList(
  items: BriefSummaryOut[],
  nextCursor: string | null = null
): BriefListOut {
  return { items, next_cursor: nextCursor }
}

/**
 * `GET /briefs/{id}` for a list item: the item plus its brief document, removed facts, script
 * and video (no unsure facts: a passed brief marks them in its facts instead). The verdict rows are left empty; the board doesn't show them.
 */
export function briefDetail(
  item: BriefSummaryOut,
  brief: BriefDocOut | null,
  removedFacts: RemovedFactOut[] = [],
  script: ScriptOut | null = null,
  video: VideoOut | null = null
): BriefOut {
  return {
    ...item,
    brief,
    verdicts: [],
    removed_facts: removedFacts,
    unsure_facts: [],
    fact_check_counts: null,
    script,
    video,
  }
}

/** The failure reasons a script job writes, copied from `src/simone/board_script_job.py`. */
export const SCRIPT_REASONS = {
  INTERRUPTED: "Interrupted",
  PROMPT_UNREADABLE: "The scriptwriter prompt couldn't be read",
  TIMEOUT: "The writing model took too long to answer",
}

/** A ready script of three frames, written with prompt `promptVersion`. */
export function sampleScript(promptVersion: number): ScriptOut {
  return {
    status: "ready",
    prompt_name: "scriptwriter/write_script",
    prompt_version: promptVersion,
    failure_reason: null,
    frames: [
      {
        title: "Hook",
        voiceover:
          "Your heart beats alone. An octopus has three doing the job.",
        scene: "An octopus drifts over a reef, its body pulsing.",
      },
      {
        title: "Why three",
        voiceover:
          "Two push blood through the gills, one sends it round the body.",
        scene: "A simple drawing of three hearts lights up one by one.",
      },
      {
        title: "Ending",
        voiceover:
          "So when it swims, one heart stops, and it would rather crawl.",
        scene: "The octopus settles on the sand and walks away.",
      },
    ],
  }
}

/**
 * The octopus brief written the angle-first way: it answers `angle.angle_question` (and has no
 * angle), with a one-sentence answer citing its facts.
 */
export function questionBrief(
  topic: string,
  angle: QuestionOnBrief,
  answerIsChecked = false
): { brief: BriefDocOut; removedFacts: RemovedFactOut[] } {
  const { brief, removedFacts } = octopusBrief(topic)
  return {
    brief: {
      ...brief,
      angle: null,
      // Only the question and who asked it: the try and the first angle are the card's.
      angle_question: angle.angle_question,
      angle_source: angle.angle_source,
      answer: {
        text: "Two hearts push blood through the gills and the third sends it round the body, because their copper-based blood carries oxygen less well.",
        claim_ids: ["c1", "c2"],
      },
      answer_is_checked: answerIsChecked,
    },
    removedFacts,
  }
}

/**
 * A ready brief as the gate leaves it (an old one, made before angle first): a summary and angle, key points, facts with their quotes
 * and sources (one marked unsure), a caveat, and one fact the gate removed.
 */
export function octopusBrief(topic: string): {
  brief: BriefDocOut
  removedFacts: RemovedFactOut[]
} {
  return {
    brief: {
      topic,
      topic_type: "evergreen",
      researched_at: "2026-11-27T11:04:00Z",
      summary: {
        text: "Octopuses have two hearts that pump blood through the gills and a third that pumps it round the body. Their copper-based blood carries oxygen less well than ours, so the extra pumping helps.",
        claim_ids: ["c1", "c2"],
      },
      angle: {
        text: "The systemic heart stops while an octopus swims, which is why they would rather crawl.",
        claim_ids: ["c3"],
      },
      // An old brief: written before angle first, so it has an angle and no question.
      angle_question: null,
      angle_source: null,
      answer: null,
      answer_is_checked: false,
      key_points: [
        {
          id: "k1",
          text: "Two branchial hearts serve the gills; one systemic heart serves the body.",
          claim_ids: ["c1"],
        },
        {
          id: "k2",
          text: "Haemocyanin, a copper protein, turns their blood blue.",
          claim_ids: ["c2"],
        },
      ],
      claims: [
        {
          id: "c1",
          text: "An octopus has three hearts: two pump blood through the gills and one pumps it to the rest of the body.",
          quotes: [
            {
              source_id: "s1",
              text: "Two of the hearts work exclusively to move blood beyond the animal's gills, while the third keeps circulation flowing for the organs.",
            },
          ],
          source_ids: ["s1", "s2"],
          support: "corroborated",
          disputed: false,
          hook_potential: true,
          checked: "pass",
          unsure_reason: null,
        },
        {
          id: "c2",
          text: "Octopus blood is blue because it carries oxygen with haemocyanin, which contains copper.",
          quotes: [
            {
              source_id: "s2",
              text: "Their blood is copper-based haemocyanin, which is more efficient than haemoglobin at transporting oxygen in cold temperatures with low oxygen.",
            },
          ],
          source_ids: ["s2"],
          support: "single_source",
          disputed: false,
          hook_potential: false,
          checked: "pass",
          unsure_reason: null,
        },
        {
          id: "c3",
          text: "The heart that serves the body stops beating while an octopus swims.",
          quotes: [
            {
              source_id: "s1",
              text: "The organ heart actually stops beating when the octopus swims.",
            },
          ],
          source_ids: ["s1"],
          support: "single_source",
          disputed: false,
          hook_potential: true,
          checked: "unsure",
          unsure_reason:
            "The quote says the heart stops, but the source doesn't say for how long or whether this holds for every species.",
        },
      ],
      caveats: [
        {
          text: "Most studies cover the common octopus; other species may differ.",
          claim_ids: ["c3"],
        },
      ],
      sources: [
        {
          id: "s1",
          title: "Why do octopuses have three hearts?",
          url: "https://ocean.si.edu/ocean-life/invertebrates/octopuses-three-hearts",
          publisher: "Smithsonian Ocean",
          author: null,
          published_date: null,
        },
        {
          id: "s2",
          title: "Octopus blood and the cold",
          url: "https://www.example.org/octopus-blood",
          publisher: "Example Marine Lab",
          author: null,
          published_date: "2024-03-02",
        },
      ],
    },
    removedFacts: [
      {
        id: "c4",
        fact: "An octopus can live for a day out of water.",
        quotes: [
          {
            source_id: "s3",
            text: "Octopuses can survive for a short time out of water.",
          },
        ],
        removed_by: "Accuracy check",
        reason:
          "The source says a short time, not a day; the fact overstates it.",
        sources: ["https://www.example.org/octopus-out-of-water"],
      },
    ],
  }
}

/** The channel the tests and mock mode log in with. */
export const SUBSPACE_TITLE = "subspace"
export const SUBSPACE_HANDLE = "@example_channel"

/** The YouTube row with nothing connected. The other states below change only what differs. */
export function notConnectedYouTube(): YouTubeAccountOut {
  return {
    state: "not_connected",
    missing_settings: [],
    channel_title: null,
    channel_handle: null,
    login_expires_at: null,
    reconnect_soon: false,
    other_channel: null,
  }
}

/** Connected as subspace (@example_channel), with a login that has days left. */
export function connectedYouTube(
  overrides: Partial<YouTubeAccountOut> = {}
): YouTubeAccountOut {
  return {
    ...notConnectedYouTube(),
    state: "connected",
    channel_title: SUBSPACE_TITLE,
    channel_handle: SUBSPACE_HANDLE,
    login_expires_at: "2026-12-22T12:00:00Z",
    ...overrides,
  }
}

/** The login has under two days left. */
export function reconnectSoonYouTube(
  loginExpiresAt: string
): YouTubeAccountOut {
  return connectedYouTube({
    reconnect_soon: true,
    login_expires_at: loginExpiresAt,
  })
}

/** A channel was saved, but its login ran out. */
export function loginRanOutYouTube(): YouTubeAccountOut {
  return connectedYouTube({ state: "login_ran_out" })
}

/** `YOUTUBE_CLIENT_ID` and `YOUTUBE_CLIENT_SECRET` are missing from `.env` (or one of them). */
export function keysMissingYouTube(
  missing: string[] = ["YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET"]
): YouTubeAccountOut {
  return {
    ...notConnectedYouTube(),
    state: "keys_missing",
    missing_settings: missing,
  }
}

/** Connected as subspace, with a login to another channel waiting for Switch. */
export function otherChannelWaitingYouTube(
  other: { title: string; handle: string | null } = {
    title: "Second channel",
    handle: "@second_channel",
  }
): YouTubeAccountOut {
  return connectedYouTube({ other_channel: other })
}

/** The Instagram account the tests and mock mode post to, without its `@`. */
export const INSTAGRAM_USERNAME = "example_account"

/** The Instagram row: connected as @example_account, or a state in which there is no account. */
export function instagramAccount(
  state: InstagramAccountOut["state"] = "connected"
): InstagramAccountOut {
  return { state, username: state === "connected" ? INSTAGRAM_USERNAME : null }
}

/** The whole `GET /connected-accounts` answer around one YouTube row and one Instagram row. */
export function connectedAccountsBody(
  youtube: YouTubeAccountOut,
  instagram: InstagramAccountOut = instagramAccount()
): ConnectedAccountsOut {
  return { youtube, instagram }
}

/** The API's own words for the refusals the page shows, copied from `connected_accounts_routes.py`. */
export const ACCOUNT_API_ERRORS = {
  KEYS_MISSING:
    "Add these to .env first: YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET.",
  NO_CHANNEL_WAITING: "No other channel is waiting. Log in again.",
  BOARD_ADDRESS_NOT_ALLOWED: "That board address isn't one this server allows.",
}

/** The post's YouTube account: connected, and the video isn't there yet. */
export function youTubePostAccount(
  overrides: Partial<PostAccountOut> = {}
): PostAccountOut {
  return {
    platform: "youtube",
    account_name: SUBSPACE_HANDLE,
    connection_status: "connected",
    connection_problem: null,
    delivery_status: "not_posted",
    address: null,
    failure_reason: null,
    may_already_be_posted: false,
    cannot_post_reason: null,
    ...overrides,
  }
}

/** The post's Instagram account: connected, and the video isn't there yet. */
export function instagramPostAccount(
  overrides: Partial<PostAccountOut> = {}
): PostAccountOut {
  return youTubePostAccount({
    platform: "instagram",
    account_name: `@${INSTAGRAM_USERNAME}`,
    ...overrides,
  })
}

/** What the API lets the owner change, worked out from the draft and the deliveries as it does. */
function whatCanBeChanged(
  draftStatus: PostOut["draft_status"],
  accounts: PostAccountOut[]
): Pick<PostOut, "can_edit" | "can_write_again"> {
  const can_edit =
    draftStatus !== "writing" &&
    !accounts.some((account) => account.delivery_status === "posting") &&
    !accounts.every((account) => account.delivery_status === "posted")
  return {
    can_edit,
    can_write_again:
      can_edit &&
      !accounts.some((account) => account.delivery_status === "posted"),
  }
}

/**
 * The post of a finished video as `GET /briefs/{id}/post` serves it: a written draft by default,
 * with both accounts connected and the video on neither.
 */
export function samplePost(overrides: Partial<PostOut> = {}): PostOut {
  const accounts = overrides.accounts ?? [
    youTubePostAccount(),
    instagramPostAccount(),
  ]
  return {
    ...whatCanBeChanged(overrides.draft_status ?? "ready", accounts),
    draft_status: "ready",
    draft_failure_reason: null,
    title: "Why pistons need four strokes",
    description:
      "A short look at how an engine breathes.\n\nIt takes four strokes.",
    credits_line: null,
    privacy: "public",
    has_ai_content: false,
    edited_by_owner: false,
    numbers_to_check: [],
    ...overrides,
    accounts,
  }
}

/** A card whose finished video has a post being written (`is_writing_post`). */
export function videoReadyWritingPostCard(factCount: number): CardOut {
  return { ...videoReadyCard(factCount), is_writing_post: true }
}
