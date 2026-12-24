import { putOwnerNoteBriefsBriefIdNotePut, type CardOut } from "./generated"
import { isErrorOut } from "./addTopic"
import { REQUEST_TIMEOUT_MS, withTimeout } from "./timeout"

/** What the note box says when the API didn't answer with a refusal it explains. */
export const SAVE_NOTE_UNREACHABLE = "Couldn't reach Simone, try again"

/** The statuses whose `{ error }` body is the API's own reason for refusing (too long, unknown brief). */
const REFUSAL_STATUSES: ReadonlySet<number> = new Set([400, 403, 404])

/** The API refused to save the note (e.g. 400: too long) and said why. */
export class SaveNoteRefusedError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.name = "SaveNoteRefusedError"
    this.status = status
  }
}

/** The longest note the server keeps, in characters (the API's `OWNER_NOTE_MAX_CHARACTERS`). */
export const OWNER_NOTE_MAX_CHARACTERS = 5000

/** The owner's note on a card as it is sent: its text, and whether it was addressed. */
export type OwnerNote = { text: string; addressed: boolean }

/**
 * `PUT /briefs/{id}/note`: saves the owner's one note on a card. The API trims the text; empty
 * text clears the note (and its Addressed tick). Resolves with the card as saved. Rejects with a
 * `SaveNoteRefusedError` for a refusal whose body passes `isErrorOut`, and with whatever went
 * wrong otherwise (no answer, the timeout, a 500, an unreadable body).
 */
export async function putOwnerNote(
  briefId: string,
  note: OwnerNote,
  timeoutMs: number = REQUEST_TIMEOUT_MS
): Promise<CardOut> {
  const result = await putOwnerNoteBriefsBriefIdNotePut({
    path: { brief_id: briefId },
    body: note,
    signal: withTimeout(new AbortController().signal, timeoutMs),
  })
  if (result.data !== undefined) return result.data

  const status = result.response?.status
  if (
    status !== undefined &&
    REFUSAL_STATUSES.has(status) &&
    isErrorOut(result.error)
  ) {
    throw new SaveNoteRefusedError(status, result.error.error)
  }
  throw new Error(
    `PUT /briefs/${briefId}/note failed (status ${status ?? "none"})`,
    { cause: result.error }
  )
}

/** The line shown under the note box for a failed save. */
export function saveNoteFailureMessage(error: unknown): string {
  return error instanceof SaveNoteRefusedError
    ? error.message
    : SAVE_NOTE_UNREACHABLE
}
