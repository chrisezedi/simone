import type { PostOut } from "@/api/generated"

/**
 * Whether the post read after a Write again got no answer shows that a new draft was started,
 * using only what the API returns.
 *
 * - A draft being written now is the new one: the button is off while one is being written, so it
 *   can't be an old one.
 * - A draft that has already finished shows in the post: its text, the failure it ended with, its
 *   status, or the owner's "edited" mark (only a finished draft clears it) differ from before.
 *
 * What can't be shown: a post exactly as before. That means either the request never arrived or a
 * draft finished with the very same result, and the API gives nothing to tell them apart (the post
 * has no draft number or time). The caller must say so instead of guessing.
 */
export function postShowsANewDraft(before: PostOut, after: PostOut): boolean {
  if (after.draft_status === "writing") return true
  return (
    after.draft_status !== before.draft_status ||
    after.draft_failure_reason !== before.draft_failure_reason ||
    after.title !== before.title ||
    after.description !== before.description ||
    (before.edited_by_owner && !after.edited_by_owner)
  )
}
