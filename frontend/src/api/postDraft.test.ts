import { delay, http, HttpResponse } from "msw"
import { describe, expect, it } from "vitest"

import { server } from "@/test/server"

import {
  POST_UNREACHABLE,
  PostRefusedError,
  fetchPost,
  savePostEdits,
  postFailureSentence,
  requestPublish,
  requestAnotherDraft,
  isPostBusy,
} from "./postDraft"

describe("requestPublish", () => {
  it("sends the board address and returns the outcome", async () => {
    let received: unknown = null
    server.use(
      http.post("*/briefs/b_1/post/open", async ({ request }) => {
        received = await request.json()
        return HttpResponse.json({ outcome: "ready", login_url: null })
      })
    )
    const outcome = await requestPublish("b_1", "http://localhost:5173")
    expect(outcome).toEqual({ outcome: "ready", login_url: null })
    expect(received).toEqual({ board_address: "http://localhost:5173" })
  })

  it("rejects with the server's own sentence for a refusal", async () => {
    server.use(
      http.post("*/briefs/b_1/post/open", () =>
        HttpResponse.json(
          {
            error: "Couldn't reach Google. Check your internet and try again.",
          },
          { status: 503 }
        )
      )
    )
    const failure = await requestPublish("b_1", "http://x").catch(
      (error: unknown) => error
    )
    expect(failure).toBeInstanceOf(PostRefusedError)
    expect(postFailureSentence(failure)).toBe(
      "Couldn't reach Google. Check your internet and try again."
    )
  })

  it("rejects with a plain error, not a refusal, when no answer comes in time", async () => {
    server.use(
      http.post("*/briefs/b_1/post/open", async () => {
        await delay(300)
        return HttpResponse.json({ outcome: "ready", login_url: null })
      })
    )
    const failure = await requestPublish("b_1", "http://x", 20).catch(
      (error: unknown) => error
    )
    expect(failure).toBeInstanceOf(Error)
    expect(failure).not.toBeInstanceOf(PostRefusedError)
    expect(postFailureSentence(failure)).toBe(POST_UNREACHABLE)
  })
})

describe("fetchPost", () => {
  it("is null when the video has no post yet", async () => {
    server.use(
      http.get("*/briefs/b_1/post", () =>
        HttpResponse.json(
          { error: "This video has no post yet." },
          { status: 404 }
        )
      )
    )
    expect(await fetchPost("b_1")).toBeNull()
  })
})

describe("savePostEdits and requestAnotherDraft", () => {
  it("refuses with the server's sentence on a 400 or 409", async () => {
    server.use(
      http.post("*/briefs/b_1/post/edit", () =>
        HttpResponse.json(
          { error: "The title can be at most 100 characters." },
          { status: 400 }
        )
      ),
      http.post("*/briefs/b_1/post/write-again", () =>
        HttpResponse.json(
          { error: "A draft is already being written." },
          { status: 409 }
        )
      )
    )
    const edit = await savePostEdits("b_1", { title: "x" }).catch(
      (e: unknown) => e
    )
    expect(postFailureSentence(edit)).toBe(
      "The title can be at most 100 characters."
    )
    const again = await requestAnotherDraft("b_1", false).catch(
      (e: unknown) => e
    )
    expect(postFailureSentence(again)).toBe("A draft is already being written.")
  })
})

describe("isPostBusy", () => {
  it("is true while a draft is being written or a post is waiting or posting", () => {
    expect(isPostBusy({ draft_status: "writing", status: "draft" })).toBe(true)
    expect(isPostBusy({ draft_status: "ready", status: "waiting" })).toBe(true)
    expect(isPostBusy({ draft_status: "ready", status: "posting" })).toBe(true)
    expect(isPostBusy({ draft_status: "ready", status: "draft" })).toBe(false)
    expect(isPostBusy({ draft_status: "failed", status: "draft" })).toBe(false)
  })
})
