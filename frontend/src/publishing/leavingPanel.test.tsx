import { act, screen, waitFor, within } from "@testing-library/react"
import { delay, HttpResponse } from "msw"
import { describe, expect, it } from "vitest"

import { samplePost } from "@/mocks/fixtures"
import { openReviewOf } from "@/test/openReview"
import { refusal, VIDEO_TOPIC } from "@/test/servePost"

const QUESTION = "Leave without saving?"

function titleField(review: HTMLElement) {
  return within(review).getByRole("textbox", { name: "Title" })
}

describe("leaving the review with text that isn't saved", () => {
  it("closes at once, sending nothing, when nothing is unsaved", async () => {
    const { api, user } = await openReviewOf(samplePost())
    await user.keyboard("{Escape}")
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
    expect(api.edits).toEqual([])
  })

  it.each([
    [
      "Escape",
      async (user: Awaited<ReturnType<typeof openReviewOf>>["user"]) => {
        await user.keyboard("{Escape}")
      },
    ],
    [
      "the X",
      async (user: Awaited<ReturnType<typeof openReviewOf>>["user"]) => {
        await user.click(screen.getByRole("button", { name: "Close" }))
      },
    ],
    [
      "a click outside",
      async (user: Awaited<ReturnType<typeof openReviewOf>>["user"]) => {
        const overlay = document.querySelector("[data-slot='sheet-overlay']")
        if (overlay === null) throw new Error("no overlay")
        await user.click(overlay)
      },
    ],
  ])(
    "with %s, a failed save keeps the sheet open and asks what to do",
    async (_way, close) => {
      const { api, user, review } = await openReviewOf(samplePost())
      api.answerEdit = () =>
        refusal(
          409,
          "This post is no longer a draft, so its text can't be changed."
        )
      await user.type(titleField(review), "!")

      await close(user)

      const question = await within(review).findByRole("group", {
        name: QUESTION,
      })
      expect(question.textContent).toContain("This post is no longer a draft")
      await waitFor(() => expect(document.activeElement).toBe(question))
      expect(screen.getByRole("dialog", { name: "Review post" })).toBeTruthy()
      expect(titleField(review)).toHaveProperty(
        "value",
        "Why pistons need four strokes!"
      )

      await user.click(
        within(question).getByRole("button", { name: "Keep editing" })
      )
      expect(within(review).queryByRole("group", { name: QUESTION })).toBeNull()
      expect(titleField(review)).toHaveProperty(
        "value",
        "Why pistons need four strokes!"
      )
    }
  )

  it("names the limit that stops the text being saved, and closes on Leave without saving", async () => {
    const { api, user, review } = await openReviewOf(samplePost())
    await user.clear(titleField(review))

    await user.keyboard("{Escape}")

    const question = await within(review).findByRole("group", {
      name: QUESTION,
    })
    expect(question.textContent).toContain("The title can't be empty.")
    expect(api.edits).toEqual([])
    await user.click(
      within(question).getByRole("button", { name: "Leave without saving" })
    )
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
    expect(api.edits).toEqual([])
  })

  it("Back to the topic asks the same question, and Leave without saving goes back", async () => {
    const { user, review } = await openReviewOf(samplePost())
    await user.type(titleField(review), "<")
    await user.click(
      within(review).getByRole("button", { name: "Back to the topic" })
    )

    const question = await within(review).findByRole("group", {
      name: QUESTION,
    })
    expect(question.textContent).toContain("The title can't contain < or >.")
    await user.click(
      within(question).getByRole("button", { name: "Leave without saving" })
    )
    expect(
      await screen.findByRole("dialog", { name: VIDEO_TOPIC })
    ).toBeTruthy()
  })

  it("shows the save under way, and a second close press breaks nothing", async () => {
    const { api, user, review } = await openReviewOf(samplePost())
    api.answerEdit = async () => {
      await delay(150)
      return undefined
    }
    await user.type(titleField(review), "!")

    await user.keyboard("{Escape}")
    expect(await within(review).findByText("Saving…")).toBeTruthy()
    await user.keyboard("{Escape}")

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
    expect(api.edits).toHaveLength(1)
    await act(async () => {
      await delay(50)
    })
    expect(api.post?.title).toBe("Why pistons need four strokes!")
  })

  it("never uses window.confirm", async () => {
    const original = window.confirm
    let called = false
    window.confirm = () => {
      called = true
      return true
    }
    try {
      const { api, user, review } = await openReviewOf(samplePost())
      api.answerEdit = () => HttpResponse.error()
      await user.type(titleField(review), "!")
      await user.keyboard("{Escape}")
      await within(review).findByRole("group", { name: QUESTION })
      expect(called).toBe(false)
    } finally {
      window.confirm = original
    }
  })
})
