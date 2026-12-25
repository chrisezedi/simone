import { http, HttpResponse } from "msw"

import type {
  BriefOut,
  BriefSummaryOut,
  EditPostRequest,
  PostOut,
  SendPostOut,
} from "@/api/generated"
import { briefHandler, listHandler } from "@/mocks/handlers"
import {
  briefDetail,
  briefItem,
  briefList,
  madeVideo,
  octopusBrief,
  samplePost,
  sampleScript,
  videoReadyCard,
} from "@/mocks/fixtures"

import { server } from "./server"

export const VIDEO_TOPIC = "How a piston engine works"
export const VIDEO_ID = "b_1"

export const OTHER_VIDEO_ID = "b_2"
export const OTHER_VIDEO_TOPIC = "Why cats purr"

/** Serves the board with one finished-video card, and its brief, so its panel can be opened. */
export function serveFinishedVideoBoard(
  cardOverrides: Partial<BriefSummaryOut["card"]> = {},
  { withOtherVideo = false }: { withOtherVideo?: boolean } = {}
) {
  const finished = (id: string, topic: string): BriefSummaryOut =>
    briefItem({
      id,
      topic,
      card: { ...videoReadyCard(12), ...cardOverrides },
    })
  const items = [
    finished(VIDEO_ID, VIDEO_TOPIC),
    ...(withOtherVideo ? [finished(OTHER_VIDEO_ID, OTHER_VIDEO_TOPIC)] : []),
  ]
  const details = new Map<string, BriefOut>(
    items.map((item) => {
      const { brief, removedFacts } = octopusBrief(item.topic)
      return [
        item.id,
        briefDetail(item, brief, removedFacts, sampleScript(5), madeVideo()),
      ]
    })
  )
  server.use(
    listHandler(briefList(items)),
    briefHandler((id) => details.get(id)).handler
  )
}

export type PostServer = {
  /** The first video's post as the API holds it now; `null` until Publish makes it. */
  post: PostOut | null
  /** Any video's post as the API holds it (each video has its own). */
  postOf: (briefId: string) => PostOut | null
  setPostOf: (briefId: string, post: PostOut | null) => void
  /** The video of every Publish request. */
  openedBriefIds: string[]
  edits: EditPostRequest[]
  /** The video each entry of `edits` was sent for. */
  editedBriefIds: string[]
  writeAgains: boolean[]
  postReads: number
  /** What Publish answers; the default makes the video's post and says `ready`. */
  answerOpen: (briefId: string) => Response | Promise<Response>
  /** What an edit answers, or `undefined` to apply it as the API would. */
  answerEdit: (
    changes: EditPostRequest
  ) => Response | undefined | Promise<Response | undefined>
  answerWriteAgain: () => Response | undefined | Promise<Response | undefined>
  /** The body of every Post request, exactly as it was sent. */
  sent: unknown[]
  /** What Post answers, or `undefined` to start posting as the API would. */
  answerSend: () => Response | undefined | Promise<Response | undefined>
}

export function refusal(status: number, error: string): Response {
  return HttpResponse.json({ error }, { status })
}

/** `answerSend` for a login that is needed: nothing was posted anywhere. */
export function loginNeeded(loginUrl: string | null): Response {
  const answer: SendPostOut = { outcome: "login_needed", login_url: loginUrl }
  return HttpResponse.json(answer, { status: 202 })
}

/** The platforms a Post request asks for, as the API reads them. */
function platformsIn(body: unknown): Set<string> {
  const accounts: unknown =
    typeof body === "object" && body !== null && "accounts" in body
      ? body.accounts
      : null
  const platforms = new Set<string>()
  if (!Array.isArray(accounts)) return platforms
  for (const account of accounts) {
    const ticked: unknown = account
    if (
      typeof ticked === "object" &&
      ticked !== null &&
      "platform" in ticked &&
      typeof ticked.platform === "string"
    )
      platforms.add(ticked.platform)
  }
  return platforms
}

/** The post once the platforms are being posted to, as the API holds it. */
function postBeingSent(post: PostOut, platforms: Set<string>): PostOut {
  return {
    ...post,
    can_edit: false,
    can_write_again: false,
    accounts: post.accounts.map((account) =>
      platforms.has(account.platform)
        ? { ...account, delivery_status: "posting", failure_reason: null }
        : account
    ),
  }
}

/** The fields of an edit request body, as the API reads them. */
function editRequestFrom(body: unknown): EditPostRequest {
  const changes: EditPostRequest = {}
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

/** Installs the five post routes over in-memory posts (one per video) and returns what they saw. */
export function servePost(initial: PostOut | null): PostServer {
  const posts = new Map<string, PostOut>()
  if (initial !== null) posts.set(VIDEO_ID, initial)
  const setPostOf = (briefId: string, post: PostOut | null) => {
    if (post === null) posts.delete(briefId)
    else posts.set(briefId, post)
  }
  const state: PostServer = {
    get post() {
      return posts.get(VIDEO_ID) ?? null
    },
    set post(post: PostOut | null) {
      setPostOf(VIDEO_ID, post)
    },
    postOf: (briefId) => posts.get(briefId) ?? null,
    setPostOf,
    openedBriefIds: [],
    edits: [],
    editedBriefIds: [],
    writeAgains: [],
    postReads: 0,
    answerOpen: (briefId) => {
      if (!posts.has(briefId)) posts.set(briefId, samplePost())
      return HttpResponse.json({ outcome: "ready" })
    },
    answerEdit: () => undefined,
    answerWriteAgain: () => undefined,
    sent: [],
    answerSend: () => undefined,
  }
  server.use(
    http.get("*/briefs/:id/post", ({ params }) => {
      state.postReads += 1
      const post = posts.get(String(params.id))
      return post === undefined
        ? refusal(404, "This video has no post yet.")
        : HttpResponse.json(post)
    }),
    http.post("*/briefs/:id/post/open", ({ params }) => {
      const briefId = String(params.id)
      state.openedBriefIds.push(briefId)
      return state.answerOpen(briefId)
    }),
    http.post("*/briefs/:id/post/edit", async ({ params, request }) => {
      const briefId = String(params.id)
      const changes = editRequestFrom(await request.json())
      state.edits.push(changes)
      state.editedBriefIds.push(briefId)
      const answer = await state.answerEdit(changes)
      if (answer !== undefined) return answer
      const post = posts.get(briefId)
      if (post === undefined) return refusal(404, "This video has no post yet.")
      const edited: PostOut = {
        ...post,
        ...(changes.title != null && { title: changes.title }),
        ...(changes.description != null && {
          description: changes.description,
        }),
        ...(changes.privacy != null && { privacy: changes.privacy }),
        edited_by_owner: true,
      }
      posts.set(briefId, edited)
      return HttpResponse.json(edited)
    }),
    http.post("*/briefs/:id/post/write-again", async ({ params, request }) => {
      const briefId = String(params.id)
      const body: unknown = await request.json()
      const replace =
        typeof body === "object" &&
        body !== null &&
        "replace_my_edits" in body &&
        body.replace_my_edits === true
      state.writeAgains.push(replace)
      const answer = await state.answerWriteAgain()
      if (answer !== undefined) return answer
      const post = posts.get(briefId)
      if (post !== undefined)
        posts.set(briefId, { ...post, draft_status: "writing" })
      return HttpResponse.json({ draft_status: "writing" }, { status: 202 })
    }),
    http.post("*/briefs/:id/post/send", async ({ params, request }) => {
      const briefId = String(params.id)
      const body: unknown = await request.json()
      state.sent.push(body)
      const answer = await state.answerSend()
      if (answer !== undefined) return answer
      const post = posts.get(briefId)
      if (post !== undefined)
        posts.set(briefId, postBeingSent(post, platformsIn(body)))
      const accepted: SendPostOut = { outcome: "posting", login_url: null }
      return HttpResponse.json(accepted, { status: 202 })
    })
  )
  return state
}

/** The review panel's dialog, found by its name. */
export const REVIEW_NAME = "Review post"
