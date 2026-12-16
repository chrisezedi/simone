/** Said after a login or a Switch. True only while the row says a channel is connected. */
export const CONNECTED_SENTENCE_TEXT = "Connected."

/**
 * The plain sentence for each login result Simone's return from Google puts in the address
 * (`?login=<result>`). A result with no entry says nothing: `other_channel` because the row
 * already says it, and any word this board doesn't know because it is never shown.
 */
const SENTENCES: ReadonlyMap<string, string> = new Map([
  ["connected", CONNECTED_SENTENCE_TEXT],
  ["cancelled", "Login cancelled"],
  ["permission_missing", "Simone needs both boxes ticked. Log in again."],
  [
    "no_long_lived_login",
    "Google didn't give Simone a long-lived login. Log in again.",
  ],
  [
    "no_channel",
    "That Google account has no YouTube channel. Log in with one that does.",
  ],
  ["keys_refused", "Google didn't accept the YouTube keys in .env"],
  [
    "google_unreachable",
    "Couldn't reach Google. Check your internet and try again.",
  ],
  ["google_refused", "The login didn't work. Try again."],
])

/** The sentence to show for a login result, or null when there is nothing to say. */
export function loginSentenceFor(result: string): string | null {
  return SENTENCES.get(result) ?? null
}

/** The `login` word in an address's query string (`window.location.search`), if any. */
export function readLoginResult(search: string): string | null {
  return new URLSearchParams(search).get("login")
}

/** Whether the result is one the owner must act on, so it is shown as a problem. */
export function isProblemResult(result: string): boolean {
  return result !== "connected" && result !== "cancelled"
}
