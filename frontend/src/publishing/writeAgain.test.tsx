import { act, waitFor, within } from "@testing-library/react"
import { delay, http, HttpResponse } from "msw"
import { afterEach, describe, expect, it, vi } from "vitest"

import { POST_POLL_MS, postQueryKey } from "@/api/postDraft"
import { briefQueryKey } from "@/board/briefQuery"
import { samplePost } from "@/mocks/fixtures"
import { openReviewOf } from "@/test/openReview"
import { holdUntilReleased } from "@/test/holdUntilReleased"
import { server } from "@/test/server"
import { refusal, VIDEO_ID } from "@/test/servePost"

afterEach(() => {
  vi.restoreAllMocks()
})

describe("Write again", () => {
  it("asks for a new draft straight away when the owner hasn't edited, and shows Writing…", async () => {
    const confirm = vi.spyOn(window, "confirm")
    const { api, user, review } = await openReviewOf(samplePost())

    await user.click(
      within(review).getByRole("button", { name: "Write again" })
    )

    await waitFor(() => expect(api.writeAgains).toEqual([false]))
    expect(await within(review).findByText("Writing…")).toBeTruthy()
    expect(
      within(review).getByRole("textbox", { name: "Title" })
    ).toHaveProperty("disabled", true)
    expect(confirm).not.toHaveBeenCalled()
  })

  it("asks first, inside the panel, when the owner has edited, and replaces only on a yes", async () => {
    const confirm = vi.spyOn(window, "confirm")
    const { api, user, review } = await openReviewOf(
      samplePost({ edited_by_owner: true })
    )

    await user.click(
      within(review).getByRole("button", { name: "Write again" })
    )

    const question = await within(review).findByRole("group", {
      name: "Write again?",
    })
    expect(within(question).getByText(/replaces your changes/)).toBeTruthy()
    expect(api.writeAgains).toEqual([])
    expect(confirm).not.toHaveBeenCalled()

    await user.click(
      within(question).getByRole("button", { name: "Replace my changes" })
    )
    await waitFor(() => expect(api.writeAgains).toEqual([true]))
    expect(await within(review).findByText("Writing…")).toBeTruthy()
  })

  it("keeps the text and sends nothing when the owner says Keep my text", async () => {
    const { api, user, review } = await openReviewOf(
      samplePost({ edited_by_owner: true })
    )
    await user.click(
      within(review).getByRole("button", { name: "Write again" })
    )
    await user.click(
      await within(review).findByRole("button", { name: "Keep my text" })
    )

    expect(
      within(review).queryByRole("group", { name: "Write again?" })
    ).toBeNull()
    expect(api.writeAgains).toEqual([])
    expect(
      within(review).getByRole("button", { name: "Write again" })
    ).toBeTruthy()
  })

  it("saves changes typed but not yet saved, then asks", async () => {
    const { api, user, review } = await openReviewOf(samplePost())
    await user.type(within(review).getByRole("textbox", { name: "Title" }), "!")

    await user.click(
      within(review).getByRole("button", { name: "Write again" })
    )

    await within(review).findByRole("group", { name: "Write again?" })
    expect(api.edits).toEqual([{ title: "Why pistons need four strokes!" }])
    expect(api.writeAgains).toEqual([])
  })

  it("asks when the server says the post was edited somewhere else", async () => {
    const { api, user, review } = await openReviewOf(samplePost())
    api.answerWriteAgain = () => {
      api.post = samplePost({ edited_by_owner: true })
      return refusal(
        409,
        "You've changed this text yourself, and writing again replaces your changes."
      )
    }

    await user.click(
      within(review).getByRole("button", { name: "Write again" })
    )

    await within(review).findByRole("group", { name: "Write again?" })
  })

  it("shows the server's sentence when Write again is refused", async () => {
    const { api, user, review } = await openReviewOf(samplePost())
    api.answerWriteAgain = () =>
      refusal(409, "A draft is already being written.")

    await user.click(
      within(review).getByRole("button", { name: "Write again" })
    )

    expect(
      (
        await within(review).findByText("A draft is already being written.")
      ).getAttribute("role")
    ).toBe("alert")
  })

  it("is sent once for a double click", async () => {
    const { api, user, review } = await openReviewOf(samplePost())
    api.answerWriteAgain = () => undefined
    await user.dblClick(
      within(review).getByRole("button", { name: "Write again" })
    )
    await act(async () => {
      await delay(50)
    })
    expect(api.writeAgains).toHaveLength(1)
  })

  it("shows the new draft's text once it is written, and drops the owner's replaced changes", async () => {
    const { api, user, review, queryClient } = await openReviewOf(
      samplePost({ edited_by_owner: true })
    )
    await user.click(
      within(review).getByRole("button", { name: "Write again" })
    )
    await user.click(
      await within(review).findByRole("button", { name: "Replace my changes" })
    )
    await within(review).findByText("Writing…")

    api.post = samplePost({ title: "A fresh title", draft_status: "ready" })
    await act(async () => {
      await queryClient.invalidateQueries({ queryKey: postQueryKey("b_1") })
    })

    await waitFor(() =>
      expect(
        within(review).getByRole("textbox", { name: "Title" })
      ).toHaveProperty("value", "A fresh title")
    )
    expect(within(review).queryByText("Writing…")).toBeNull()
  })

  it("keeps the old text when the new draft can't be written, and says so", async () => {
    const { api, review, queryClient } = await openReviewOf(
      samplePost({ title: "My own title", edited_by_owner: true })
    )
    api.post = samplePost({
      title: "My own title",
      edited_by_owner: true,
      draft_status: "failed",
      draft_failure_reason: "The writing model took too long to answer",
    })
    await act(async () => {
      await queryClient.invalidateQueries({ queryKey: postQueryKey("b_1") })
    })

    expect(
      await within(review).findByText(
        "Simone couldn't write the draft: The writing model took too long to answer. Press Write again, or write the text yourself below."
      )
    ).toBeTruthy()
    expect(
      within(review).getByRole("textbox", { name: "Title" })
    ).toHaveProperty("value", "My own title")
  })
})

describe("Write again when Simone doesn't answer", () => {
  it("treats the request as accepted when a new draft is being written", async () => {
    const { api, user, review } = await openReviewOf(samplePost())
    api.answerWriteAgain = () => {
      api.post = samplePost({ draft_status: "writing" })
      return HttpResponse.error()
    }

    await user.click(
      within(review).getByRole("button", { name: "Write again" })
    )

    expect(await within(review).findByText("Writing…")).toBeTruthy()
    expect(within(review).queryByRole("alert")).toBeNull()
    expect(api.writeAgains).toEqual([false])
  })

  it("treats the request as accepted when the new draft has already been written", async () => {
    const { api, user, review } = await openReviewOf(samplePost())
    api.answerWriteAgain = () => {
      api.post = samplePost({ title: "Already written" })
      return HttpResponse.error()
    }

    await user.click(
      within(review).getByRole("button", { name: "Write again" })
    )

    await waitFor(() =>
      expect(
        within(review).getByRole("textbox", { name: "Title" })
      ).toHaveProperty("value", "Already written")
    )
    expect(within(review).queryByRole("alert")).toBeNull()
  })

  it("treats a draft that has already failed since the press as accepted", async () => {
    const { api, user, review } = await openReviewOf(samplePost())
    api.answerWriteAgain = () => {
      api.post = samplePost({
        draft_status: "failed",
        draft_failure_reason: "The writing model took too long to answer",
      })
      return HttpResponse.error()
    }

    await user.click(
      within(review).getByRole("button", { name: "Write again" })
    )

    expect(
      await within(review).findByText(/Simone couldn't write the draft/)
    ).toBeTruthy()
    expect(within(review).queryByText(/didn't answer/)).toBeNull()
  })

  it("says it can't tell, and doesn't say try again, when the post looks exactly as before", async () => {
    const { api, user, review } = await openReviewOf(samplePost())
    api.answerWriteAgain = () => HttpResponse.error()

    await user.click(
      within(review).getByRole("button", { name: "Write again" })
    )

    const alert = await within(review).findByRole("alert")
    expect(alert.textContent).toBe(
      "Simone didn't answer, and this panel can't tell whether a new draft was started. Check the cost on the video's panel before pressing Write again: a new draft adds about a cent."
    )
    expect(alert.textContent).not.toMatch(/try again/i)
  })

  it("says it can't tell when the post can't be read either", async () => {
    const { api, user, review } = await openReviewOf(samplePost())
    api.answerWriteAgain = () => {
      server.use(http.get("*/briefs/:id/post", () => HttpResponse.error()))
      return HttpResponse.error()
    }

    await user.click(
      within(review).getByRole("button", { name: "Write again" })
    )

    expect((await within(review).findByRole("alert")).textContent).toMatch(
      /can't tell whether a new draft was started/
    )
  })
})

describe("Write again and saving", () => {
  it("waits for a save in progress before it sends, then shows the new draft", async () => {
    const { api, user, review, queryClient } = await openReviewOf(
      samplePost({ edited_by_owner: true })
    )
    await user.click(
      within(review).getByRole("button", { name: "Write again" })
    )
    const question = await within(review).findByRole("group", {
      name: "Write again?",
    })
    const saveAnswer = holdUntilReleased()
    api.answerEdit = async () => {
      await saveAnswer.released
      return undefined
    }
    await user.type(within(review).getByRole("textbox", { name: "Title" }), "!")
    await user.tab() // the save is sent and waits

    await user.click(
      within(question).getByRole("button", { name: "Replace my changes" })
    )
    await act(async () => {
      await delay(100)
    })
    expect(api.edits).toHaveLength(1)
    expect(api.writeAgains).toEqual([])

    saveAnswer.release()
    await waitFor(() => expect(api.writeAgains).toEqual([true]))
    await within(review).findByText("Writing…")

    api.post = samplePost({ title: "The new draft" })
    await act(async () => {
      await queryClient.invalidateQueries({ queryKey: postQueryKey(VIDEO_ID) })
    })
    await waitFor(() =>
      expect(
        within(review).getByRole("textbox", { name: "Title" })
      ).toHaveProperty("value", "The new draft")
    )
  })

  it("is sent once for a double click on Replace my changes while a save is still running", async () => {
    const { api, user, review } = await openReviewOf(
      samplePost({ edited_by_owner: true })
    )
    await user.click(
      within(review).getByRole("button", { name: "Write again" })
    )
    const question = await within(review).findByRole("group", {
      name: "Write again?",
    })
    api.answerEdit = async () => {
      await delay(150)
      return undefined
    }
    await user.type(within(review).getByRole("textbox", { name: "Title" }), "!")
    await user.tab()

    await user.dblClick(
      within(question).getByRole("button", { name: "Replace my changes" })
    )
    await act(async () => {
      await delay(400)
    })

    expect(api.writeAgains).toEqual([true])
  })

  it("is sent once for a double click on Write again while a save is still running", async () => {
    const { api, user, review } = await openReviewOf(samplePost())
    api.answerEdit = async () => {
      await delay(150)
      return HttpResponse.json(samplePost({ privacy: "unlisted" }))
    }
    await user.click(within(review).getByRole("radio", { name: "Unlisted" }))

    await user.dblClick(
      within(review).getByRole("button", { name: "Write again" })
    )
    await act(async () => {
      await delay(400)
    })

    expect(api.writeAgains).toEqual([false])
  })
})

describe("Write again and the privacy choice", () => {
  it("doesn't write again, says why, and keeps the choice when it can't be saved", async () => {
    const { api, user, review } = await openReviewOf(samplePost())
    api.answerEdit = () => HttpResponse.error()
    await user.click(within(review).getByRole("radio", { name: "Private" }))
    await within(review).findByText(/Not saved/)

    await user.click(
      within(review).getByRole("button", { name: "Write again" })
    )

    expect(
      await within(review).findByText(
        "Your choice of who can see the video isn't saved, so Simone didn't write again. Your choice is still here."
      )
    ).toBeTruthy()
    expect(api.writeAgains).toEqual([])
    expect(
      within(review).getByRole("radio", { name: "Private" })
    ).toHaveProperty("checked", true)
  })

  it("saves a choice that failed earlier before it writes again, and keeps it afterwards", async () => {
    const { api, user, review } = await openReviewOf(samplePost())
    api.answerEdit = () => HttpResponse.error()
    await user.click(within(review).getByRole("radio", { name: "Private" }))
    await within(review).findByText(/Not saved/)
    // Choosing who can see the video doesn't count as changing the text.
    api.answerEdit = () => {
      api.post = samplePost({ privacy: "private" })
      return HttpResponse.json(samplePost({ privacy: "private" }))
    }

    await user.click(
      within(review).getByRole("button", { name: "Write again" })
    )

    await waitFor(() => expect(api.writeAgains).toEqual([false]))
    expect(api.post?.privacy).toBe("private")
    expect(
      within(review).getByRole("radio", { name: "Private" })
    ).toHaveProperty("checked", true)
  })
})

describe("keeping the panel up to date", () => {
  it("is not asked again while no draft is being written", async () => {
    const { api } = await openReviewOf(samplePost())
    const reads = api.postReads
    await act(async () => {
      await delay(100)
    })
    expect(api.postReads).toBe(reads)
  })

  it("asks again every 3 seconds while the draft is being written, shows it when ready, and reads the costs again", async () => {
    const reads: string[] = []
    server.events.on("request:start", ({ request }) => {
      if (request.method === "GET") reads.push(new URL(request.url).pathname)
    })
    const { api, review, queryClient } = await openReviewOf(
      samplePost({ draft_status: "writing", title: "Placeholder" })
    )
    const postReadsBefore = reads.filter((path) =>
      path.endsWith("/post")
    ).length
    const boardReadsBefore = reads.filter((path) => path === "/briefs").length

    await waitFor(
      () => expect(api.postReads).toBeGreaterThan(postReadsBefore),
      {
        timeout: POST_POLL_MS + 2000,
      }
    )
    expect(within(review).getByText("Writing…")).toBeTruthy()

    api.post = samplePost({ title: "Written at last" })
    await waitFor(
      () =>
        expect(
          within(review).getByRole("textbox", { name: "Title" })
        ).toHaveProperty("value", "Written at last"),
      { timeout: POST_POLL_MS + 2000 }
    )
    expect(within(review).queryByText("Writing…")).toBeNull()
    // The card's cost is read again at once; the panel's own cost line is read again when the
    // topic's panel comes back (it isn't on screen now).
    await waitFor(() =>
      expect(reads.filter((path) => path === "/briefs").length).toBeGreaterThan(
        boardReadsBefore
      )
    )
    expect(queryClient.getQueryState(briefQueryKey("b_1"))?.isInvalidated).toBe(
      true
    )
    server.events.removeAllListeners()
  }, 20_000)
})
