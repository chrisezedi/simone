import {
  POST_UNREACHABLE,
  PostRefusedError,
  fetchPost,
  requestPublish,
} from "@/api/postDraft"
import { isWebAddress } from "@/api/connectedAccounts"
import { loginSentenceFor } from "@/accounts/loginResult"

/** What the panel says when Simone gave a login address that isn't a web address. */
export const LOGIN_ADDRESS_REFUSED =
  "Simone gave an address that isn't a web address, so the login wasn't opened. Try again."

/** What happened when Publish was pressed. */
export type PublishResult =
  /** The post is there: open the review panel. */
  | { kind: "ready" }
  /** The saved login no longer works: send the tab to Google. */
  | { kind: "go_to_google"; address: string }
  /** Nothing was made; say why. */
  | { kind: "failed"; sentence: string }

/**
 * Presses Publish for one video: asks Simone to check the login and make the post.
 *
 * `mayOpenGoogle` is false when the owner has just come back from Google: if the login is refused
 * again straight after, the answer is a sentence, never another trip to Google (that would loop).
 *
 * When no answer comes (a timeout), the post may have been made anyway, so it is read before
 * anything is said to have failed.
 */
export async function publishVideo(
  briefId: string,
  boardAddress: string,
  mayOpenGoogle: boolean
): Promise<PublishResult> {
  try {
    const answer = await requestPublish(briefId, boardAddress)
    if (answer.outcome === "ready") return { kind: "ready" }
    if (!mayOpenGoogle || answer.login_url === null)
      return {
        kind: "failed",
        sentence: loginSentenceFor("google_refused") ?? "",
      }
    if (!isWebAddress(answer.login_url))
      return { kind: "failed", sentence: LOGIN_ADDRESS_REFUSED }
    return { kind: "go_to_google", address: answer.login_url }
  } catch (error) {
    if (error instanceof PostRefusedError)
      return { kind: "failed", sentence: error.message }
    return await readPostAfterNoAnswer(briefId)
  }
}

async function readPostAfterNoAnswer(briefId: string): Promise<PublishResult> {
  try {
    if ((await fetchPost(briefId)) !== null) return { kind: "ready" }
  } catch {
    // Still no answer: the same sentence as no post at all.
  }
  return { kind: "failed", sentence: POST_UNREACHABLE }
}
