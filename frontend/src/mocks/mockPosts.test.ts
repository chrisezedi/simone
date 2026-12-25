import { describe, expect, it } from "vitest"

import type { PostAccountOut } from "@/api/generated"
import {
  fetchPost,
  savePostEdits,
  requestPublish,
  requestAnotherDraft,
  requestSendPost,
} from "@/api/postDraft"
import { server } from "@/test/server"

import {
  FAILED_ON_INSTAGRAM_ID,
  FAILING_DRAFT_ID,
  MOVED_FILE_ID,
  NUMBERS_TO_CHECK_ID,
  ON_YOUTUBE_ONLY_ID,
  POSTING_MS,
  WRITTEN_DRAFT_ID,
  WRITING_MS,
  createMockPosts,
} from "./mockPosts"

function serve(
  clock: { now: number },
  youTubeConnection: PostAccountOut["connection_status"] = "connected"
) {
  const posts = createMockPosts({
    youTubeConnection: () => youTubeConnection,
    isDown: () => false,
    now: () => clock.now,
    topicOf: (id) => `Topic of ${id}`,
  })
  server.use(...posts.handlers)
  return posts
}

function sendTo(briefId: string, ...platforms: PostAccountOut["platform"][]) {
  return requestSendPost(briefId, {
    title: "T",
    description: "D",
    privacy: "public",
    accounts: platforms.map((platform) => ({ platform, account_name: "@x" })),
    board_address: "http://localhost:5175",
  })
}

describe("mock mode's posting", () => {
  it("sends Post to Google when the login ran out, back to the same video, posting nothing", async () => {
    const clock = { now: 0 }
    const posts = serve(clock, "login_ran_out")
    await requestPublish(WRITTEN_DRAFT_ID)
    clock.now = WRITING_MS + 1
    expect(await sendTo(WRITTEN_DRAFT_ID, "youtube", "instagram")).toEqual({
      outcome: "login_needed",
      login_url: `http://localhost:5175/?video=${WRITTEN_DRAFT_ID}&login=connected&mockaccount=connected`,
    })
    expect(posts.deliveriesOf(WRITTEN_DRAFT_ID)).toEqual([])
  })

  it("posts to both connected accounts after a few seconds, the same on the card", async () => {
    const clock = { now: 0 }
    const posts = serve(clock)
    await requestPublish(WRITTEN_DRAFT_ID)
    clock.now = WRITING_MS + 1
    await sendTo(WRITTEN_DRAFT_ID, "youtube", "instagram")
    const sending = await fetchPost(WRITTEN_DRAFT_ID)
    expect(sending?.accounts.map((account) => account.delivery_status)).toEqual(
      ["posting", "posting"]
    )
    expect(sending?.can_edit).toBe(false)
    clock.now += POSTING_MS + 1
    expect(
      posts
        .deliveriesOf(WRITTEN_DRAFT_ID)
        .map(({ platform, status }) => [platform, status])
    ).toEqual([
      ["youtube", "posted"],
      ["instagram", "posted"],
    ])
  })

  it("has a video on YouTube only, and one that failed on Instagram", async () => {
    serve({ now: 0 })
    const one = await fetchPost(ON_YOUTUBE_ONLY_ID)
    expect(one?.accounts.map((account) => account.delivery_status)).toEqual([
      "posted",
      "not_posted",
    ])
    expect(one?.can_write_again).toBe(false)
    expect(one?.can_edit).toBe(true)
    const other = await fetchPost(FAILED_ON_INSTAGRAM_ID)
    expect(other?.accounts.map((account) => account.delivery_status)).toEqual([
      "posted",
      "failed",
    ])
    expect(other?.accounts[1]?.failure_reason).toBeTruthy()
  })
})

describe("mock mode's posts", () => {
  it("writes a draft over a few seconds, then it is ready", async () => {
    const clock = { now: 0 }
    serve(clock)
    expect((await requestPublish(WRITTEN_DRAFT_ID)).outcome).toBe("ready")
    expect((await fetchPost(WRITTEN_DRAFT_ID))?.draft_status).toBe("writing")
    clock.now = WRITING_MS + 1
    const written = await fetchPost(WRITTEN_DRAFT_ID)
    expect(written?.draft_status).toBe("ready")
    expect(written?.title).toContain("Topic of")
    expect(written?.numbers_to_check).toEqual([])
  })

  it("has a draft that fails, keeping the topic as the title, and Write again then works", async () => {
    const clock = { now: 0 }
    serve(clock)
    await requestPublish(FAILING_DRAFT_ID)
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
    serve(clock)
    await requestPublish(NUMBERS_TO_CHECK_ID)
    clock.now = WRITING_MS + 1
    const post = await fetchPost(NUMBERS_TO_CHECK_ID)
    expect(post?.numbers_to_check.length).toBeGreaterThan(0)
    expect(post?.credits_line).not.toBeNull()
  })

  it("has a post that can't be posted because the file moved", async () => {
    const clock = { now: 0 }
    serve(clock)
    await requestPublish(MOVED_FILE_ID)
    clock.now = WRITING_MS + 1
    expect(
      (await fetchPost(MOVED_FILE_ID))?.accounts.map(
        (account) => account.cannot_post_reason
      )
    ).toEqual([
      "The video file was moved or deleted",
      "The video file was moved or deleted",
    ])
  })

  it("saves edits as the server does, refusing what it refuses and while writing", async () => {
    const clock = { now: 0 }
    serve(clock)
    await requestPublish(WRITTEN_DRAFT_ID)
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
