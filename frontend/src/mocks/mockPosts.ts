import { http, HttpResponse } from "msw"

import type { PostOut } from "@/api/generated"
import { descriptionProblem, titleProblem } from "@/publishing/postFieldRules"

/**
 * Mock mode's post routes (the review panel). Each seeded finished video shows one story:
 *
 * - `b_mock_0009` "How bridges stay up": a draft that is written (Publish, then a few seconds).
 * - `b_mock_0011`: the draft can't be written; the title is the topic, and Write again works.
 * - `b_mock_0012`: the draft has numbers to check, a credits line and AI content.
 * - `b_mock_0010`: the video file was moved, so the final button is replaced by the reason.
 * - Login needed: the default (`?mockaccount=` unset). Publish then sends the tab to a "Google"
 *   that is the board itself, coming back with `mockaccount=connected`, so the next Publish works.
 */
export const WRITTEN_DRAFT_ID = "b_mock_0009"
export const MOVED_FILE_ID = "b_mock_0010"
export const FAILING_DRAFT_ID = "b_mock_0011"
export const NUMBERS_TO_CHECK_ID = "b_mock_0012"

/** How long a mock draft takes to write. */
export const WRITING_MS = 5000

const CREDITS_LINE =
  "Photos edited, credited on screen. Licences: https://creativecommons.org/licenses/by/4.0/"
const FAILURE_REASON = "The writing model took too long to answer"
const MOVED_SENTENCE = "The video file was moved or deleted"
const CHANNEL = "@example_channel"

type DraftAttempt = { startedAt: number; succeeds: boolean; applied: boolean }

type MockPost = {
  topic: string
  title: string
  description: string
  privacy: PostOut["privacy"]
  edited: boolean
  attempt: DraftAttempt
}

type MockPostsOptions = {
  isConnected: () => boolean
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

export function createMockPosts({
  isConnected,
  isDown,
  now,
  topicOf,
}: MockPostsOptions) {
  const posts = new Map<string, MockPost>()

  function isWriting(post: MockPost): boolean {
    return now() - post.attempt.startedAt < WRITING_MS
  }

  function postOut(briefId: string, post: MockPost): PostOut {
    const writing = isWriting(post)
    const failed = !writing && !post.attempt.succeeds
    return {
      status: "draft",
      draft_status: writing ? "writing" : failed ? "failed" : "ready",
      draft_failure_reason: failed ? FAILURE_REASON : null,
      title: post.title,
      description: post.description,
      credits_line: briefId === NUMBERS_TO_CHECK_ID ? CREDITS_LINE : null,
      privacy: post.privacy,
      has_ai_content: briefId === NUMBERS_TO_CHECK_ID,
      edited_by_owner: post.edited,
      numbers_to_check: writing ? [] : numbersFor(briefId),
      channel_name: CHANNEL,
      cannot_post_reason: briefId === MOVED_FILE_ID ? MOVED_SENTENCE : null,
      posting_failure_reason: null,
      youtube_address: null,
    }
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
    http.post("*/briefs/:id/post/open", async ({ params, request }) => {
      if (isDown()) return HttpResponse.error()
      const id = typeof params.id === "string" ? params.id : ""
      const body: unknown = await request.json()
      const boardAddress =
        typeof body === "object" &&
        body !== null &&
        "board_address" in body &&
        typeof body.board_address === "string"
          ? body.board_address
          : ""
      if (!isConnected())
        return HttpResponse.json({
          outcome: "login_needed",
          login_url: `${boardAddress}/?video=${id}&login=connected&mockaccount=connected`,
        })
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
        })
      }
      return HttpResponse.json({ outcome: "ready", login_url: null })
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
  ]

  return {
    handlers,
    /** The card shows "Writing post…" while this is true. */
    isWritingPost: (briefId: string): boolean => {
      const post = posts.get(briefId)
      return post !== undefined && isWriting(post)
    },
  }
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
