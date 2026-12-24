import { postMoveToIssuesBriefsBriefIdMoveToIssuesPost } from "./generated"
import { isErrorOut } from "./addTopic"
import { REQUEST_TIMEOUT_MS, withTimeout } from "./timeout"

/** What the card says when the API didn't answer with a refusal it explains. */
export const MOVE_TO_ISSUES_UNREACHABLE = "Couldn't reach Simone, try again"

/** The statuses whose `{ error }` body is the API's own reason for refusing. */
const REFUSAL_STATUSES: ReadonlySet<number> = new Set([403, 404])

/** The API refused to move the card to Issues (403 or 404) and said why. */
export class MoveToIssuesRefusedError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.name = "MoveToIssuesRefusedError"
    this.status = status
  }
}

/**
 * `POST /briefs/{id}/move-to-issues`, for the Move to Issues button on a card. The card then
 * shows under Issues and stays there; moving it again changes nothing. Resolves on 200. Rejects
 * with a `MoveToIssuesRefusedError` for a refusal whose body passes `isErrorOut`, and with
 * whatever went wrong otherwise (no answer, the timeout, a 500, an unreadable body).
 */
export async function postMoveToIssues(
  briefId: string,
  timeoutMs: number = REQUEST_TIMEOUT_MS
): Promise<void> {
  const result = await postMoveToIssuesBriefsBriefIdMoveToIssuesPost({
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
    throw new MoveToIssuesRefusedError(status, result.error.error)
  }
  throw new Error(
    `POST /briefs/${briefId}/move-to-issues failed (status ${status ?? "none"})`,
    { cause: result.error }
  )
}

/** The line shown under the card's button for a failed request. */
export function moveToIssuesFailureMessage(error: unknown): string {
  return error instanceof MoveToIssuesRefusedError
    ? error.message
    : MOVE_TO_ISSUES_UNREACHABLE
}
