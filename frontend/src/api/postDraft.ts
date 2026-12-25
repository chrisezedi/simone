import { queryOptions } from "@tanstack/react-query"

import { isErrorOut } from "./addTopic"
import {
  getPostBriefsBriefIdPostGet,
  postEditBriefsBriefIdPostEditPost,
  postOpenBriefsBriefIdPostOpenPost,
  postSendBriefsBriefIdPostSendPost,
  postWriteAgainBriefsBriefIdPostWriteAgainPost,
  type EditPostRequest,
  type OpenPostOut,
  type PostOut,
  type SendPostOut,
  type SendPostRequest,
} from "./generated"
import { getPostBriefsBriefIdPostGetQueryKey } from "./generated/@tanstack/react-query.gen"
import { REQUEST_TIMEOUT_MS, withTimeout } from "./timeout"

/** What the review panel says when the API didn't answer with a refusal it explains. */
export const POST_UNREACHABLE = "Couldn't reach Simone, try again"

/**
 * Reading or saving the post waits longer than other requests: Simone may first ask Instagram
 * which account is connected, which can take 4 seconds.
 */
export const POST_ANSWER_WAIT_MS = 10_000

/** Post waits longest: Simone checks the accounts with both Instagram and Google first. */
export const SEND_WAIT_MS = 20_000

/** While a draft is being written, the panel asks for the post this often. */
export const POST_POLL_MS = 3000

/** The statuses whose `{ error }` body is the API's own reason for refusing. */
const REFUSAL_STATUSES: ReadonlySet<number> = new Set([400, 404, 409, 503])

/** The API refused a post request and said why, in a sentence for the owner. */
export class PostRefusedError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.name = "PostRefusedError"
    this.status = status
  }
}

/** The refusal the API explained, or a plain error for anything else (no answer, a 500). */
function failureOf(
  what: string,
  result: { response?: Response; error?: unknown }
): Error {
  const status = result.response?.status
  if (
    status !== undefined &&
    REFUSAL_STATUSES.has(status) &&
    isErrorOut(result.error)
  ) {
    return new PostRefusedError(status, result.error.error)
  }
  return new Error(`${what} failed (status ${status ?? "none"})`, {
    cause: result.error,
  })
}

/** The sentence to show for a failed post request: the server's own, or the plain fallback. */
export function postFailureSentence(error: unknown): string {
  return error instanceof PostRefusedError ? error.message : POST_UNREACHABLE
}

/** The sentence with a full stop at its end, unless it already ends with a full stop, ! or ?. */
export function endSentence(sentence: string): string {
  const trimmed = sentence.trim()
  return /[.!?]$/.test(trimmed) ? trimmed : `${trimmed}.`
}

/**
 * `POST /briefs/{id}/post/open`, the Publish button. Rejects with a
 * `PostRefusedError` for a refusal the API explains, and with a plain error when no answer came:
 * the caller then reads the post before saying anything failed.
 */
export async function requestPublish(
  briefId: string,
  timeoutMs: number = REQUEST_TIMEOUT_MS
): Promise<OpenPostOut> {
  const result = await postOpenBriefsBriefIdPostOpenPost({
    path: { brief_id: briefId },
    signal: withTimeout(new AbortController().signal, timeoutMs),
  })
  if (result.data !== undefined) return result.data
  throw failureOf(`POST /briefs/${briefId}/post/open`, result)
}

/** `GET /briefs/{id}/post`; `null` when the video has no post yet (a normal 404). */
export async function fetchPost(
  briefId: string,
  timeoutMs: number = POST_ANSWER_WAIT_MS
): Promise<PostOut | null> {
  const result = await getPostBriefsBriefIdPostGet({
    path: { brief_id: briefId },
    signal: withTimeout(new AbortController().signal, timeoutMs),
  })
  if (result.data !== undefined) return result.data
  if (result.response?.status === 404) return null
  throw failureOf(`GET /briefs/${briefId}/post`, result)
}

/** `POST /briefs/{id}/post/edit`: saves the fields given and returns the post as it now is. */
export async function savePostEdits(
  briefId: string,
  changes: EditPostRequest,
  timeoutMs: number = POST_ANSWER_WAIT_MS
): Promise<PostOut> {
  const result = await postEditBriefsBriefIdPostEditPost({
    path: { brief_id: briefId },
    body: changes,
    signal: withTimeout(new AbortController().signal, timeoutMs),
  })
  if (result.data !== undefined) return result.data
  throw failureOf(`POST /briefs/${briefId}/post/edit`, result)
}

/** `POST /briefs/{id}/post/write-again`: resolves on 202, once the new draft is being written. */
export async function requestAnotherDraft(
  briefId: string,
  replaceMyEdits: boolean,
  timeoutMs: number = REQUEST_TIMEOUT_MS
): Promise<void> {
  const result = await postWriteAgainBriefsBriefIdPostWriteAgainPost({
    path: { brief_id: briefId },
    body: { replace_my_edits: replaceMyEdits },
    signal: withTimeout(new AbortController().signal, timeoutMs),
  })
  if (result.data !== undefined) return
  throw failureOf(`POST /briefs/${briefId}/post/write-again`, result)
}

/**
 * `POST /briefs/{id}/post/send`, the Post button: sends the video, with what is on screen, to
 * every ticked account. When a login is needed nothing is posted, and the answer says where to go.
 */
export async function requestSendPost(
  briefId: string,
  approved: SendPostRequest,
  timeoutMs: number = SEND_WAIT_MS
): Promise<SendPostOut> {
  const result = await postSendBriefsBriefIdPostSendPost({
    path: { brief_id: briefId },
    body: approved,
    signal: withTimeout(new AbortController().signal, timeoutMs),
  })
  if (result.data !== undefined) return result.data
  throw failureOf(`POST /briefs/${briefId}/post/send`, result)
}

/** The query key of a video's post, `GET /briefs/{id}/post`. */
export function postQueryKey(briefId: string) {
  return getPostBriefsBriefIdPostGetQueryKey({ path: { brief_id: briefId } })
}

/** Work is going on at Simone's end, so the panel keeps asking: a draft, or a post on its way. */
export function isPostBusy(
  post: Pick<PostOut, "draft_status" | "accounts">
): boolean {
  return (
    post.draft_status === "writing" ||
    post.accounts.some((account) => account.delivery_status === "posting")
  )
}

/**
 * The post for the review panel. It asks again every 3 s while work is going on, and not otherwise
 * (an edit's reply and a focus return keep it fresh). A missing post is an error here: the panel
 * is only opened once Publish has made it.
 */
export function postQueryOptions(briefId: string) {
  return queryOptions({
    queryKey: postQueryKey(briefId),
    queryFn: async () => {
      const post = await fetchPost(briefId)
      if (post === null) throw new Error("This video has no post yet.")
      return post
    },
    refetchInterval: (query) =>
      query.state.data !== undefined && isPostBusy(query.state.data)
        ? POST_POLL_MS
        : false,
    retry: false,
  })
}
