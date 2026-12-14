import { postRetryResearchBriefsBriefIdRetryPost } from "./generated"
import { isErrorOut } from "./addTopic"
import { REQUEST_TIMEOUT_MS, withTimeout } from "./timeout"

/** What the card says when the API didn't answer with a refusal it explains. */
export const RETRY_RESEARCH_UNREACHABLE = "Couldn't reach Simone, try again"

/** The statuses whose `{ error }` body is the API's own reason for refusing. */
const REFUSAL_STATUSES: ReadonlySet<number> = new Set([404, 409, 503])

/** The API refused to research the topic again (404, 409 or 503) and said why. */
export class RetryResearchRefusedError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.name = "RetryResearchRefusedError"
    this.status = status
  }
}

/**
 * `POST /briefs/{id}/retry`, for the Retry button on a research card that didn't pass. A new
 * research run on the same topic takes the card's place. Resolves on 202. Rejects with a
 * `RetryResearchRefusedError` for a refusal whose body passes `isErrorOut`, and with whatever
 * went wrong otherwise (no answer, the timeout, a 500, an unreadable body).
 */
export async function postRetryResearch(
  briefId: string,
  timeoutMs: number = REQUEST_TIMEOUT_MS
): Promise<void> {
  const result = await postRetryResearchBriefsBriefIdRetryPost({
    path: { brief_id: briefId },
    signal: withTimeout(new AbortController().signal, timeoutMs),
  })
  if (result.data !== undefined) return

  const status = result.response?.status
  if (
    status !== undefined &&
    REFUSAL_STATUSES.has(status) &&
    isErrorOut(result.error)
  ) {
    throw new RetryResearchRefusedError(status, result.error.error)
  }
  throw new Error(
    `POST /briefs/${briefId}/retry failed (status ${status ?? "none"})`,
    { cause: result.error }
  )
}

/** The line shown under the card's button for a failed request. */
export function retryResearchFailureMessage(error: unknown): string {
  return error instanceof RetryResearchRefusedError
    ? error.message
    : RETRY_RESEARCH_UNREACHABLE
}
