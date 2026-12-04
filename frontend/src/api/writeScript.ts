import { postScriptBriefsBriefIdScriptPost } from "./generated"
import { isErrorOut } from "./addTopic"
import { REQUEST_TIMEOUT_MS, withTimeout } from "./timeout"

/** What the card says when the API didn't answer with a refusal it explains. */
export const WRITE_SCRIPT_UNREACHABLE = "Couldn't reach Simone, try again"

/** The statuses whose `{ error }` body is the API's own reason for refusing (spec, section 2). */
const REFUSAL_STATUSES: ReadonlySet<number> = new Set([404, 409, 503])

/** The API refused to write the script (404, 409 or 503) and said why. */
export class ScriptRefusedError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.name = "ScriptRefusedError"
    this.status = status
  }
}

/**
 * `POST /briefs/{id}/script`, for the Write script and Retry buttons. Resolves on 202. Rejects
 * with a `ScriptRefusedError` for a refusal whose body passes `isErrorOut`, and with whatever
 * went wrong otherwise (no answer, the timeout, a 500, an unreadable body).
 */
export async function postWriteScript(
  briefId: string,
  timeoutMs: number = REQUEST_TIMEOUT_MS
): Promise<void> {
  const result = await postScriptBriefsBriefIdScriptPost({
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
    throw new ScriptRefusedError(status, result.error.error)
  }
  throw new Error(
    `POST /briefs/${briefId}/script failed (status ${status ?? "none"})`,
    {
      cause: result.error,
    }
  )
}

/** The line shown under the card's button for a failed request. */
export function writeScriptFailureMessage(error: unknown): string {
  return error instanceof ScriptRefusedError
    ? error.message
    : WRITE_SCRIPT_UNREACHABLE
}
