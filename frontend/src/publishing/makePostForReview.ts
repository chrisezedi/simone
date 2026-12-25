import {
  POST_UNREACHABLE,
  PostRefusedError,
  fetchPost,
  requestPublish,
} from "@/api/postDraft"

/** What happened when Publish was pressed. */
export type PublishResult =
  /** The post is there: open the review panel. */
  | { kind: "ready" }
  /** Nothing was made; say why. */
  | { kind: "failed"; sentence: string }

/**
 * Presses Publish for one video: asks Simone to make its post, if it has none yet.
 *
 * When no answer comes (a timeout), the post may have been made anyway, so it is read before
 * anything is said to have failed.
 */
export async function makePostForReview(
  briefId: string
): Promise<PublishResult> {
  try {
    await requestPublish(briefId)
    return { kind: "ready" }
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
