import { postStopVideoBriefsBriefIdVideoStopPost } from "./generated"
import { isErrorOut } from "./addTopic"
import { REQUEST_TIMEOUT_MS, withTimeout } from "./timeout"

/** What the card says when the API didn't answer with a refusal it explains. */
export const STOP_VIDEO_UNREACHABLE = "Couldn't reach Simone, try again"

/** The statuses whose `{ error }` body is the API's own reason for refusing. */
const REFUSAL_STATUSES: ReadonlySet<number> = new Set([404, 409])

/** The API refused to stop the video (it isn't waiting or being made) and said why. */
export class StopRefusedError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.name = "StopRefusedError"
    this.status = status
  }
}

/**
 * `POST /briefs/{id}/video/stop`, for the card's Stop button. Resolves on 202: a waiting video
 * has stopped, or one being made will stop at its next check. Rejects with a `StopRefusedError`
 * for a refusal the API explains, and with whatever went wrong otherwise.
 */
export async function postStopVideo(
  briefId: string,
  timeoutMs: number = REQUEST_TIMEOUT_MS
): Promise<void> {
  const result = await postStopVideoBriefsBriefIdVideoStopPost({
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
    throw new StopRefusedError(status, result.error.error)
  }
  throw new Error(
    `POST /briefs/${briefId}/video/stop failed (status ${status ?? "none"})`,
    { cause: result.error }
  )
}

/** The line shown under the Stop button for a failed request. */
export function stopVideoFailureMessage(error: unknown): string {
  return error instanceof StopRefusedError
    ? error.message
    : STOP_VIDEO_UNREACHABLE
}
