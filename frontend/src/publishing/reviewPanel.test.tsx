import { act, screen, waitFor, within } from "@testing-library/react"
import { HttpResponse } from "msw"
import { describe, expect, it } from "vitest"

import {
  instagramPostAccount,
  samplePost,
  youTubePostAccount,
} from "@/mocks/fixtures"
import { openReviewOf } from "@/test/openReview"
import { VIDEO_TOPIC } from "@/test/servePost"

const CREDITS =
  "Photos edited, credited on screen. Licences: https://creativecommons.org/licenses/by/4.0/"

describe("the review panel", () => {
  it("shows the draft: title, description, who can see it, and the counts", async () => {
    const { review } = await openReviewOf(
      samplePost({
        title: "Why pistons need four strokes",
        description: "Short text.",
      })
    )
    expect(
      within(review).getByRole("textbox", { name: "Title" })
    ).toHaveProperty("value", "Why pistons need four strokes")
    expect(
      within(review).getByRole("textbox", { name: "Description" })
    ).toHaveProperty("value", "Short text.")
    expect(within(review).getByText("29 / 100")).toBeTruthy()
    expect(within(review).getByText("11 / 2,200")).toBeTruthy()
    const privacy = within(review).getByRole("group", {
      name: "Who can see it on YouTube",
    })
    expect(
      within(privacy).getByRole("radio", { name: "Public" })
    ).toHaveProperty("checked", true)
    expect(within(privacy).getAllByRole("radio")).toHaveLength(3)
  })

  it("names the topic and moves focus to its heading", async () => {
    const { review } = await openReviewOf(samplePost())
    const heading = within(review).getByRole("heading", { name: "Review post" })
    await waitFor(() => expect(document.activeElement).toBe(heading))
    expect(within(review).getByText(VIDEO_TOPIC)).toBeTruthy()
  })

  it("says Writing… and can't be edited while the draft is being written", async () => {
    const { review } = await openReviewOf(
      samplePost({ draft_status: "writing" })
    )
    expect(within(review).getByText("Writing…")).toBeTruthy()
    expect(
      within(review).getByRole("textbox", { name: "Title" })
    ).toHaveProperty("disabled", true)
    expect(
      within(review).getByRole("textbox", { name: "Description" })
    ).toHaveProperty("disabled", true)
    for (const radio of within(review).getAllByRole("radio"))
      expect(radio).toHaveProperty("disabled", true)
    expect(
      within(review).getByRole("button", { name: "Write again" })
    ).toHaveProperty("disabled", true)
  })

  it("shows the credits line as fixed text under the description, and counts it", async () => {
    const { review } = await openReviewOf(
      samplePost({ description: "abc", credits_line: CREDITS })
    )
    expect(within(review).getByText(CREDITS)).toBeTruthy()
    expect(
      within(review).queryByRole("textbox", { name: /credits/i })
    ).toBeNull()
    // 3 + the blank line (2) + the credits line.
    expect(
      within(review).getByText(`${3 + 2 + CREDITS.length} / 2,200`)
    ).toBeTruthy()
  })

  it("says whether the video counts as AI content", async () => {
    const { review } = await openReviewOf(samplePost({ has_ai_content: true }))
    expect(within(review).getByText(/AI content: on/i)).toBeTruthy()
  })

  it("names the numbers to check, and says nothing when there are none", async () => {
    const { review } = await openReviewOf(
      samplePost({ numbers_to_check: ["1923", "4,000"] })
    )
    expect(
      within(review).getByText(
        /Check these numbers against the script: 1923, 4,000/
      )
    ).toBeTruthy()
  })

  it("has no numbers note when there are no numbers to check", async () => {
    const { review } = await openReviewOf(samplePost())
    expect(within(review).queryByText(/Check these numbers/)).toBeNull()
  })

  it.each([
    "The video file was moved or deleted",
    "Simone isn't allowed to open the video file",
  ])("shows %s for both accounts, and Post stays off", async (reason) => {
    const { review } = await openReviewOf(
      samplePost({
        accounts: [
          youTubePostAccount({ cannot_post_reason: reason }),
          instagramPostAccount({ cannot_post_reason: reason }),
        ],
      })
    )
    expect(within(review).getAllByText(reason)).toHaveLength(2)
    for (const box of within(review).getAllByRole("checkbox"))
      expect(box).toHaveProperty("disabled", true)
    expect(within(review).getByRole("button", { name: "Post" })).toHaveProperty(
      "disabled",
      true
    )
  })

  it("says a failed draft's reason, keeps the text, and offers Write again", async () => {
    const { review } = await openReviewOf(
      samplePost({
        draft_status: "failed",
        draft_failure_reason: "The writing model took too long to answer",
        title: "How a piston engine works",
        description: "",
      })
    )
    expect(
      within(review).getByText(
        "Simone couldn't write the draft: The writing model took too long to answer. Press Write again, or write the text yourself below."
      )
    ).toBeTruthy()
    expect(
      within(review).getByRole("textbox", { name: "Title" })
    ).toHaveProperty("value", "How a piston engine works")
    expect(
      within(review).getByRole("button", { name: "Write again" })
    ).toHaveProperty("disabled", false)
  })

  it("goes back to the topic with a way back, and puts focus on Publish", async () => {
    const { user, review } = await openReviewOf(samplePost())
    await user.click(
      within(review).getByRole("button", { name: "Back to the topic" })
    )
    const topic = await screen.findByRole("dialog", { name: VIDEO_TOPIC })
    expect(screen.queryByRole("dialog", { name: "Review post" })).toBeNull()
    await waitFor(() =>
      expect(document.activeElement).toBe(
        within(topic).getByRole("button", { name: "Publish" })
      )
    )
    void act
  })

  it("says the title can't be empty when the post from Simone has an empty title, edited or not", async () => {
    const { review } = await openReviewOf(samplePost({ title: "" }))
    expect(within(review).getByText("The title can't be empty.")).toBeTruthy()
    expect(
      within(review)
        .getByRole("textbox", { name: "Title" })
        .getAttribute("aria-invalid")
    ).toBe("true")
  })

  it("says Simone couldn't find a number in the script or the checked facts", async () => {
    const { review } = await openReviewOf(
      samplePost({ numbers_to_check: ["1,300"] })
    )
    expect(
      within(review).getByText(
        "Check these numbers against the script: 1,300. Simone couldn't find them in the script or the checked facts."
      )
    ).toBeTruthy()
  })
})

describe("closing or reloading the tab", () => {
  function askBrowserToLeave(): boolean {
    const attempt = new Event("beforeunload", { cancelable: true })
    window.dispatchEvent(attempt)
    return attempt.defaultPrevented
  }

  it("asks the browser to warn only while something is unsaved", async () => {
    const { user, review } = await openReviewOf(samplePost())
    expect(askBrowserToLeave()).toBe(false)

    await user.type(within(review).getByRole("textbox", { name: "Title" }), "!")
    expect(askBrowserToLeave()).toBe(true)

    await user.tab()
    await within(review).findByText("Saved")
    expect(askBrowserToLeave()).toBe(false)
  })

  it("keeps warning while a save has failed, and stops once the panel is gone", async () => {
    const { api, user, review, unmount } = await openReviewOf(samplePost())
    api.answerEdit = () => HttpResponse.error()
    await user.type(within(review).getByRole("textbox", { name: "Title" }), "!")
    await user.tab()
    await within(review).findByRole("alert")
    expect(askBrowserToLeave()).toBe(true)

    api.answerEdit = () => undefined
    unmount()
    expect(askBrowserToLeave()).toBe(false)
  })
})
