import { http, HttpResponse } from "msw"

import type {
  CardDeliveryOut,
  PostAccountOut,
  PostOut,
  SendPostOut,
} from "@/api/generated"
import {
  isPostPlatform,
  platformName,
  type PostPlatform,
} from "@/publishing/platforms"
import { descriptionProblem, titleProblem } from "@/publishing/postFieldRules"

import {
  instagramPostAccount,
  SAMPLE_INSTAGRAM_ADDRESS,
  SAMPLE_YOUTUBE_ADDRESS,
  samplePost,
  youTubePostAccount,
} from "./fixtures"

/**
 * Mock mode's post routes (the review panel). Each seeded finished video shows one story:
 *
 * - `b_mock_0009` "How bridges stay up": a draft that is written (Publish, then a few seconds).
 * - `b_mock_0011`: the draft can't be written; the title is the topic, and Write again works.
 * - `b_mock_0012`: the draft has numbers to check, a credits line and AI content.
 * - `b_mock_0010`: the video file was moved, so neither account can be ticked.
 * - `b_mock_0013` "Why volcanoes erupt": on YouTube, not on Instagram yet.
 * - `b_mock_0015` "Why cats land on their feet": on YouTube, and it failed on Instagram.
 *
 * Instagram is always connected; YouTube is as `?mockaccount=` says, so `?mockaccount=connected`
 * shows both connected. With `?mockaccount=ran_out`, Post sends the tab to a "Google" that is the
 * board itself, coming back with `mockaccount=connected`. (That reload starts the mock over.)
 */
export const WRITTEN_DRAFT_ID = "b_mock_0009"
export const MOVED_FILE_ID = "b_mock_0010"
export const FAILING_DRAFT_ID = "b_mock_0011"
export const NUMBERS_TO_CHECK_ID = "b_mock_0012"
export const ON_YOUTUBE_ONLY_ID = "b_mock_0013"
export const FAILED_ON_INSTAGRAM_ID = "b_mock_0015"

/** How long a mock draft takes to write. */
export const WRITING_MS = 5000
/** How long the video takes to reach a platform in mock mode. */
export const POSTING_MS = 6000

const CREDITS_LINE =
  "Photos edited, credited on screen. Licences: https://creativecommons.org/licenses/by/4.0/"
const FAILURE_REASON = "The writing model took too long to answer"
const MOVED_SENTENCE = "The video file was moved or deleted"
const INSTAGRAM_FAILURE =
  "Instagram didn't accept the video. Try again in a few minutes."

const POSTED_ADDRESSES: Record<PostPlatform, string> = {
  youtube: SAMPLE_YOUTUBE_ADDRESS,
  instagram: SAMPLE_INSTAGRAM_ADDRESS,
}

type DraftAttempt = { startedAt: number; succeeds: boolean; applied: boolean }

/** A try sent at a time (it arrives after `POSTING_MS`), or one that failed. */
type MockDelivery = { sentAt: number } | { failureReason: string }

type MockPost = {
  topic: string
  title: string
  description: string
  privacy: PostOut["privacy"]
  edited: boolean
  attempt: DraftAttempt
  deliveries: Map<PostPlatform, MockDelivery>
}

type MockPostsOptions = {
  /** Whether YouTube can be posted to now. */
  youTubeConnection: () => PostAccountOut["connection_status"]
  isDown: () => boolean
  now: () => number
  topicOf: (briefId: string) => string
}

function numbersFor(briefId: string): string[] {
  return briefId === NUMBERS_TO_CHECK_ID ? ["1,300", "40"] : []
}

function writtenTitle(topic: string): string {
  return `A sample title for “${topic}”`
}

function writtenDescription(topic: string): string {
  return `A sample description for “${topic}”: in mock mode every written draft gets this one.\n\nIt has a second short paragraph.`
}

/** A post whose draft was written, and that was sent, before the page loaded. */
function alreadySentPost(
  topic: string,
  deliveries: [PostPlatform, MockDelivery][]
): MockPost {
  return {
    topic,
    title: writtenTitle(topic),
    description: writtenDescription(topic),
    privacy: "public",
    edited: false,
    attempt: { startedAt: -WRITING_MS, succeeds: true, applied: true },
    deliveries: new Map(deliveries),
  }
}

export function createMockPosts({
  youTubeConnection,
  isDown,
  now,
  topicOf,
}: MockPostsOptions) {
  const posts = new Map<string, MockPost>([
    [
      ON_YOUTUBE_ONLY_ID,
      alreadySentPost("Why volcanoes erupt", [
        ["youtube", { sentAt: now() - POSTING_MS }],
      ]),
    ],
    [
      FAILED_ON_INSTAGRAM_ID,
      alreadySentPost("Why cats land on their feet", [
        ["youtube", { sentAt: now() - POSTING_MS }],
        ["instagram", { failureReason: INSTAGRAM_FAILURE }],
      ]),
    ],
  ])

  function isWriting(post: MockPost): boolean {
    return now() - post.attempt.startedAt < WRITING_MS
  }

  function deliveryNow(
    platform: PostPlatform,
    delivery: MockDelivery
  ): CardDeliveryOut {
    if ("failureReason" in delivery)
      return {
        platform,
        status: "failed",
        address: null,
        failure_reason: delivery.failureReason,
      }
    const hasArrived = now() - delivery.sentAt >= POSTING_MS
    return {
      platform,
      status: hasArrived ? "posted" : "posting",
      address: hasArrived ? POSTED_ADDRESSES[platform] : null,
      failure_reason: null,
    }
  }

  /** The one account of how posting went, for the card and the review alike. */
  function deliveriesOf(briefId: string): CardDeliveryOut[] {
    const deliveries = posts.get(briefId)?.deliveries
    if (deliveries === undefined) return []
    return [...deliveries].map(([platform, delivery]) =>
      deliveryNow(platform, delivery)
    )
  }

  function accountsOf(briefId: string): PostAccountOut[] {
    const deliveries = deliveriesOf(briefId)
    return [youTubeAccountNow(), instagramPostAccount()].map((account) => {
      const sent = deliveries.find(
        ({ platform }) => platform === account.platform
      )
      return {
        ...account,
        cannot_post_reason: briefId === MOVED_FILE_ID ? MOVED_SENTENCE : null,
        ...(sent !== undefined && {
          delivery_status: sent.status,
          address: sent.address,
          failure_reason: sent.failure_reason,
        }),
      }
    })
  }

  function youTubeAccountNow(): PostAccountOut {
    const connection = youTubeConnection()
    if (connection === "connected") return youTubePostAccount()
    return youTubePostAccount(
      connection === "login_ran_out"
        ? {
            connection_status: connection,
            connection_problem: "You'll log in to Google when you press Post.",
          }
        : {
            connection_status: connection,
            account_name: null,
            connection_problem: "Connect it on the Connected accounts page.",
          }
    )
  }

  function postOut(briefId: string, post: MockPost): PostOut {
    const writing = isWriting(post)
    const failed = !writing && !post.attempt.succeeds
    return samplePost({
      draft_status: writing ? "writing" : failed ? "failed" : "ready",
      draft_failure_reason: failed ? FAILURE_REASON : null,
      title: post.title,
      description: post.description,
      credits_line: briefId === NUMBERS_TO_CHECK_ID ? CREDITS_LINE : null,
      privacy: post.privacy,
      has_ai_content: briefId === NUMBERS_TO_CHECK_ID,
      edited_by_owner: post.edited,
      numbers_to_check: writing ? [] : numbersFor(briefId),
      accounts: accountsOf(briefId),
    })
  }

  /**
   * A draft that has finished writing puts its text on the post the first time anyone looks, as
   * the real job saves it when done. A failed one leaves the text as it was.
   */
  function applyFinishedDraft(briefId: string): MockPost | undefined {
    const post = posts.get(briefId)
    if (post === undefined || isWriting(post) || post.attempt.applied)
      return post
    post.attempt.applied = true
    if (post.attempt.succeeds) {
      post.title = writtenTitle(post.topic)
      post.description = writtenDescription(post.topic)
    }
    return post
  }

  const handlers = [
    http.get("*/briefs/:id/post", ({ params }) => {
      if (isDown()) return HttpResponse.error()
      const id = typeof params.id === "string" ? params.id : ""
      const post = applyFinishedDraft(id)
      return post === undefined
        ? HttpResponse.json(
            { error: "This video has no post yet." },
            { status: 404 }
          )
        : HttpResponse.json(postOut(id, post))
    }),
    http.post("*/briefs/:id/post/open", ({ params }) => {
      if (isDown()) return HttpResponse.error()
      const id = typeof params.id === "string" ? params.id : ""
      if (!posts.has(id)) {
        const topic = topicOf(id)
        posts.set(id, {
          topic,
          title: topic,
          description: "",
          privacy: "public",
          edited: false,
          attempt: {
            startedAt: now(),
            succeeds: id !== FAILING_DRAFT_ID,
            applied: false,
          },
          deliveries: new Map(),
        })
      }
      return HttpResponse.json({ outcome: "ready" })
    }),
    http.post("*/briefs/:id/post/edit", async ({ params, request }) => {
      if (isDown()) return HttpResponse.error()
      const id = typeof params.id === "string" ? params.id : ""
      const post = applyFinishedDraft(id)
      if (post === undefined)
        return HttpResponse.json(
          { error: "This video has no post yet." },
          { status: 404 }
        )
      if (isWriting(post))
        return HttpResponse.json(
          {
            error:
              "A draft is being written. Wait for it to finish before editing.",
          },
          { status: 409 }
        )
      const changes = editFrom(await request.json())
      const credits = id === NUMBERS_TO_CHECK_ID ? CREDITS_LINE : null
      const refusal =
        (changes.title !== undefined ? titleProblem(changes.title) : null) ??
        (changes.description !== undefined
          ? descriptionProblem(changes.description, credits)
          : null)
      if (refusal !== null)
        return HttpResponse.json({ error: refusal }, { status: 400 })
      if (changes.title !== undefined) post.title = changes.title
      if (changes.description !== undefined)
        post.description = changes.description
      if (changes.privacy !== undefined) post.privacy = changes.privacy
      post.edited = true
      return HttpResponse.json(postOut(id, post))
    }),
    http.post("*/briefs/:id/post/write-again", async ({ params, request }) => {
      if (isDown()) return HttpResponse.error()
      const id = typeof params.id === "string" ? params.id : ""
      const post = applyFinishedDraft(id)
      if (post === undefined)
        return HttpResponse.json(
          { error: "This video has no post yet." },
          { status: 404 }
        )
      if (isWriting(post))
        return HttpResponse.json(
          { error: "A draft is already being written." },
          { status: 409 }
        )
      const body: unknown = await request.json()
      const replace =
        typeof body === "object" &&
        body !== null &&
        "replace_my_edits" in body &&
        body.replace_my_edits === true
      if (post.edited && !replace)
        return HttpResponse.json(
          {
            error:
              "You've changed this text yourself, and writing again replaces your changes. Say you want that to go ahead.",
          },
          { status: 409 }
        )
      post.attempt = { startedAt: now(), succeeds: true, applied: false }
      post.edited = false
      return HttpResponse.json({ draft_status: "writing" }, { status: 202 })
    }),
    http.post("*/briefs/:id/post/send", async ({ params, request }) => {
      if (isDown()) return HttpResponse.error()
      const id = typeof params.id === "string" ? params.id : ""
      const post = applyFinishedDraft(id)
      if (post === undefined)
        return HttpResponse.json(
          { error: "This video has no post yet." },
          { status: 404 }
        )
      const sent = sendRequestFrom(await request.json())
      const taken = deliveriesOf(id).find(
        ({ platform, status }) =>
          status !== "failed" && sent.platforms.includes(platform)
      )
      if (taken !== undefined)
        return HttpResponse.json(
          {
            error: `This video is already on ${platformName(taken.platform)}, or on its way there. Nothing new was sent.`,
          },
          { status: 409 }
        )
      if (
        sent.platforms.includes("youtube") &&
        youTubeConnection() !== "connected"
      ) {
        const loginNeeded: SendPostOut = {
          outcome: "login_needed",
          login_url: `${sent.boardAddress}/?video=${id}&login=connected&mockaccount=connected`,
        }
        return HttpResponse.json(loginNeeded, { status: 202 })
      }
      for (const platform of sent.platforms)
        post.deliveries.set(platform, { sentAt: now() })
      const posting: SendPostOut = { outcome: "posting", login_url: null }
      return HttpResponse.json(posting, { status: 202 })
    }),
  ]

  return {
    handlers,
    deliveriesOf,
    /** The card shows "Writing post…" while this is true. */
    isWritingPost: (briefId: string): boolean => {
      const post = posts.get(briefId)
      return post !== undefined && isWriting(post)
    },
  }
}

/** The ticked platforms and the board's address of a Post request. */
function sendRequestFrom(body: unknown): {
  platforms: PostPlatform[]
  boardAddress: string
} {
  if (typeof body !== "object" || body === null)
    return { platforms: [], boardAddress: "" }
  const accounts: unknown[] =
    "accounts" in body && Array.isArray(body.accounts) ? body.accounts : []
  const platforms = accounts.flatMap((account) =>
    typeof account === "object" &&
    account !== null &&
    "platform" in account &&
    typeof account.platform === "string" &&
    isPostPlatform(account.platform)
      ? [account.platform]
      : []
  )
  const boardAddress =
    "board_address" in body && typeof body.board_address === "string"
      ? body.board_address
      : ""
  return { platforms, boardAddress }
}

function editFrom(body: unknown): {
  title?: string
  description?: string
  privacy?: PostOut["privacy"]
} {
  const changes: {
    title?: string
    description?: string
    privacy?: PostOut["privacy"]
  } = {}
  if (typeof body !== "object" || body === null) return changes
  if ("title" in body && typeof body.title === "string")
    changes.title = body.title
  if ("description" in body && typeof body.description === "string")
    changes.description = body.description
  if (
    "privacy" in body &&
    (body.privacy === "public" ||
      body.privacy === "unlisted" ||
      body.privacy === "private")
  )
    changes.privacy = body.privacy
  return changes
}
