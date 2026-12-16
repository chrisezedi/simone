import { describe, expect, it } from "vitest"

import {
  fetchPost,
  savePostEdits,
  requestPublish,
  requestAnotherDraft,
} from "@/api/postDraft"
import { server } from "@/test/server"

import {
  FAILING_DRAFT_ID,
  MOVED_FILE_ID,
  NUMBERS_TO_CHECK_ID,
  WRITTEN_DRAFT_ID,
  WRITING_MS,
  createMockPosts,
} from "./mockPosts"

function serve(connected: boolean, clock: { now: number }) {
  const posts = createMockPosts({
    isConnected: () => connected,
    isDown: () => false,
    now: () => clock.now,
    topicOf: (id) => `Topic of ${id}`,
  })
  server.use(...posts.handlers)
  return posts
}

describe("mock mode's posts", () => {
  it("sends Publish to Google when the login isn't connected, and back to the same video", async () => {
    serve(false, { now: 0 })
    const answer = await requestPublish(
      WRITTEN_DRAFT_ID,
      "http://localhost:5175"
    )
    expect(answer.outcome).toBe("login_needed")
    expect(answer.login_url).toBe(
      `http://localhost:5175/?video=${WRITTEN_DRAFT_ID}&login=connected&mockaccount=connected`
    )
    expect(await fetchPost(WRITTEN_DRAFT_ID)).toBeNull()
  })

  it("writes a draft over a few seconds, then it is ready", async () => {
    const clock = { now: 0 }
    serve(true, clock)
    expect((await requestPublish(WRITTEN_DRAFT_ID, "http://x")).outcome).toBe(
      "ready"
    )
    expect((await fetchPost(WRITTEN_DRAFT_ID))?.draft_status).toBe("writing")
    clock.now = WRITING_MS + 1
    const written = await fetchPost(WRITTEN_DRAFT_ID)
    expect(written?.draft_status).toBe("ready")
    expect(written?.title).toContain("Topic of")
    expect(written?.numbers_to_check).toEqual([])
  })

  it("has a draft that fails, keeping the topic as the title, and Write again then works", async () => {
    const clock = { now: 0 }
    serve(true, clock)
    await requestPublish(FAILING_DRAFT_ID, "http://x")
    clock.now = WRITING_MS + 1
    const failed = await fetchPost(FAILING_DRAFT_ID)
    expect(failed?.draft_status).toBe("failed")
    expect(failed?.draft_failure_reason).not.toBeNull()
    expect(failed?.title).toBe(`Topic of ${FAILING_DRAFT_ID}`)

    await requestAnotherDraft(FAILING_DRAFT_ID, false)
    expect((await fetchPost(FAILING_DRAFT_ID))?.draft_status).toBe("writing")
    clock.now += WRITING_MS + 1
    expect((await fetchPost(FAILING_DRAFT_ID))?.draft_status).toBe("ready")
  })

  it("has a draft with numbers to check and a credits line", async () => {
    const clock = { now: 0 }
    serve(true, clock)
    await requestPublish(NUMBERS_TO_CHECK_ID, "http://x")
    clock.now = WRITING_MS + 1
    const post = await fetchPost(NUMBERS_TO_CHECK_ID)
    expect(post?.numbers_to_check.length).toBeGreaterThan(0)
    expect(post?.credits_line).not.toBeNull()
  })

  it("has a post that can't be posted because the file moved", async () => {
    const clock = { now: 0 }
    serve(true, clock)
    await requestPublish(MOVED_FILE_ID, "http://x")
    clock.now = WRITING_MS + 1
    expect((await fetchPost(MOVED_FILE_ID))?.cannot_post_reason).toBe(
      "The video file was moved or deleted"
    )
  })

  it("saves edits as the server does, refusing what it refuses and while writing", async () => {
    const clock = { now: 0 }
    serve(true, clock)
    await requestPublish(WRITTEN_DRAFT_ID, "http://x")
    await expect(
      savePostEdits(WRITTEN_DRAFT_ID, { title: "x" })
    ).rejects.toThrow("A draft is being written")
    clock.now = WRITING_MS + 1
    const saved = await savePostEdits(WRITTEN_DRAFT_ID, {
      title: "Mine",
      privacy: "private",
    })
    expect(saved.title).toBe("Mine")
    expect(saved.privacy).toBe("private")
    expect(saved.edited_by_owner).toBe(true)
    await expect(
      savePostEdits(WRITTEN_DRAFT_ID, { title: "a < b" })
    ).rejects.toThrow("can't contain < or >")
    await expect(requestAnotherDraft(WRITTEN_DRAFT_ID, false)).rejects.toThrow(
      "replaces your changes"
    )
    await requestAnotherDraft(WRITTEN_DRAFT_ID, true)
    expect((await fetchPost(WRITTEN_DRAFT_ID))?.draft_status).toBe("writing")
  })
})
