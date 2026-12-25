import { delay, http, HttpResponse } from "msw"
import { describe, expect, it } from "vitest"

import { instagramPostAccount, youTubePostAccount } from "@/mocks/fixtures"
import { server } from "@/test/server"

import type { SendPostRequest } from "./generated"
import {
  POST_UNREACHABLE,
  PostRefusedError,
  fetchPost,
  savePostEdits,
  postFailureSentence,
  requestPublish,
  requestAnotherDraft,
  requestSendPost,
  isPostBusy,
} from "./postDraft"

describe("requestPublish", () => {
  it("sends nothing but the video and returns the outcome", async () => {
    let received: string | null = null
    server.use(
      http.post("*/briefs/b_1/post/open", async ({ request }) => {
        received = await request.text()
        return HttpResponse.json({ outcome: "ready" })
      })
    )
    const outcome = await requestPublish("b_1")
    expect(outcome).toEqual({ outcome: "ready" })
    expect(received).toBe("")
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
    const failure = await requestPublish("b_1").catch((error: unknown) => error)
    expect(failure).toBeInstanceOf(PostRefusedError)
    expect(postFailureSentence(failure)).toBe(
      "Couldn't reach Google. Check your internet and try again."
    )
  })

  it("rejects with a plain error, not a refusal, when no answer comes in time", async () => {
    server.use(
      http.post("*/briefs/b_1/post/open", async () => {
        await delay(300)
        return HttpResponse.json({ outcome: "ready" })
      })
    )
    const failure = await requestPublish("b_1", 20).catch(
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

describe("requestSendPost", () => {
  const approved = {
    title: "T",
    description: "D",
    privacy: "public",
    accounts: [{ platform: "instagram", account_name: "@example_account" }],
    board_address: "http://x",
  } satisfies SendPostRequest

  it("sends what is on screen and returns the login address when one is needed", async () => {
    let received: unknown = null
    const answer = { outcome: "login_needed", login_url: "https://g.test/" }
    server.use(
      http.post("*/briefs/b_1/post/send", async ({ request }) => {
        received = await request.json()
        return HttpResponse.json(answer, { status: 202 })
      })
    )
    expect(await requestSendPost("b_1", approved)).toEqual(answer)
    expect(received).toEqual(approved)
  })

  it("rejects with the server's own sentence for a refusal", async () => {
    const sentence = "The connected Instagram account has changed."
    server.use(
      http.post("*/briefs/b_1/post/send", () =>
        HttpResponse.json({ error: sentence }, { status: 409 })
      )
    )
    const failure = await requestSendPost("b_1", approved).catch(
      (error: unknown) => error
    )
    expect(postFailureSentence(failure)).toBe(sentence)
  })
})

describe("isPostBusy", () => {
  it("is true while a draft is being written or any account is being posted to", () => {
    const posting = [
      youTubePostAccount({ delivery_status: "failed" }),
      instagramPostAccount({ delivery_status: "posting" }),
    ]
    const still = [
      youTubePostAccount({ delivery_status: "posted" }),
      instagramPostAccount({ delivery_status: "failed" }),
    ]
    expect(isPostBusy({ draft_status: "writing", accounts: still })).toBe(true)
    expect(isPostBusy({ draft_status: "ready", accounts: posting })).toBe(true)
    expect(isPostBusy({ draft_status: "ready", accounts: still })).toBe(false)
    expect(isPostBusy({ draft_status: "failed", accounts: still })).toBe(false)
  })
})
