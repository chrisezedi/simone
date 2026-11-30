import {
  postBriefBriefsPost,
  type CreateBriefResponse,
  type ErrorOut,
} from "./generated"
import { REQUEST_TIMEOUT_MS, withTimeout } from "./timeout"

/** What the Add topic box says when the API didn't answer with a rejection it explains. */
export const ADD_TOPIC_UNREACHABLE = "Couldn't reach Simone, try again"

/** The statuses whose `{ error }` body is the API's own reason for refusing a topic. */
const REJECTION_STATUSES: ReadonlySet<number> = new Set([400, 503])

/**
 * The API's error body, `{ "error": "…" }`. The one hand-written check on API data (ADR 0015):
 * the error arrives as unparsed JSON, so it is checked here rather than trusted.
 */
export function isErrorOut(value: unknown): value is ErrorOut {
  return (
    typeof value === "object" &&
    value !== null &&
    "error" in value &&
    typeof value.error === "string"
  )
}

/** The API refused the topic (400 or 503) and said why. */
export class TopicRejectedError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.name = "TopicRejectedError"
    this.status = status
  }
}

/**
 * `POST /briefs`. Resolves with the new brief on 202. Rejects with a `TopicRejectedError` for a
 * 400 or 503 whose body passes `isErrorOut`, and with whatever went wrong otherwise (no answer,
 * the timeout, a 500, an unreadable body).
 *
 * It reads the status itself rather than using the generated mutation, which throws only the
 * parsed body: a 500 also sends `{ error }`, and that is not a reason the topic was refused.
 */
export async function postTopic(
  topic: string,
  timeoutMs: number = REQUEST_TIMEOUT_MS
): Promise<CreateBriefResponse> {
  const result = await postBriefBriefsPost({
    body: { topic },
    signal: withTimeout(new AbortController().signal, timeoutMs),
  })
  if (result.data !== undefined) return result.data

  const status = result.response?.status
  if (
    status !== undefined &&
    REJECTION_STATUSES.has(status) &&
    isErrorOut(result.error)
  ) {
    throw new TopicRejectedError(status, result.error.error)
  }
  throw new Error(`POST /briefs failed (status ${status ?? "none"})`, {
    cause: result.error,
  })
}

/** The line shown under the Add topic box for a failed send. */
export function addTopicFailureMessage(error: unknown): string {
  return error instanceof TopicRejectedError
    ? error.message
    : ADD_TOPIC_UNREACHABLE
}
