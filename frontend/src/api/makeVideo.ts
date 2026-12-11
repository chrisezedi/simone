import { postVideoBriefsBriefIdVideoPost } from "./generated"
import { isErrorOut } from "./addTopic"
import { REQUEST_TIMEOUT_MS, withTimeout } from "./timeout"

/** What the card says when the API didn't answer with a refusal it explains. */
export const MAKE_VIDEO_UNREACHABLE = "Couldn't reach Simone, try again"

/** The statuses whose `{ error }` body is the API's own reason for refusing. */
const REFUSAL_STATUSES: ReadonlySet<number> = new Set([404, 409, 503])

/** The API refused to make the video (404, 409 or 503) and said why. */
export class VideoRefusedError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.name = "VideoRefusedError"
    this.status = status
  }
}

/**
 * `POST /briefs/{id}/video`, for the Make video button. Resolves on 202, when the video is
 * waiting its turn. Rejects with a `VideoRefusedError` for a refusal whose body passes
 * `isErrorOut`, and with whatever went wrong otherwise (no answer, the timeout, a 500).
 */
export async function postMakeVideo(
  briefId: string,
  timeoutMs: number = REQUEST_TIMEOUT_MS
): Promise<void> {
  const result = await postVideoBriefsBriefIdVideoPost({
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
    throw new VideoRefusedError(status, result.error.error)
  }
  throw new Error(
    `POST /briefs/${briefId}/video failed (status ${status ?? "none"})`,
    { cause: result.error }
  )
}

/** The line shown under the card's button for a failed request. */
export function makeVideoFailureMessage(error: unknown): string {
  return error instanceof VideoRefusedError
    ? error.message
    : MAKE_VIDEO_UNREACHABLE
}
