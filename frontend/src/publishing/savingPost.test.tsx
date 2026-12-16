import { act, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { delay, HttpResponse } from "msw"
import { describe, expect, it } from "vitest"

import type { PostOut } from "@/api/generated"
import { postQueryKey } from "@/api/postDraft"
import { BoardPage } from "@/board/BoardPage"
import { samplePost } from "@/mocks/fixtures"
import { openReviewOf } from "@/test/openReview"
import { holdUntilReleased } from "@/test/holdUntilReleased"
import { renderWithQuery } from "@/test/renderBoard"
import {
  OTHER_VIDEO_ID,
  OTHER_VIDEO_TOPIC,
  REVIEW_NAME,
  refusal,
  serveFinishedVideoBoard,
  servePost,
  VIDEO_ID,
  VIDEO_TOPIC,
} from "@/test/servePost"

function titleField(review: HTMLElement) {
  return within(review).getByRole("textbox", { name: "Title" })
}
function descriptionField(review: HTMLElement) {
  return within(review).getByRole("textbox", { name: "Description" })
}

describe("saving the owner's changes", () => {
  it("saves a changed title when the owner leaves the field, sending only that field", async () => {
    const { api, user, review } = await openReviewOf(samplePost())

    await user.clear(titleField(review))
    await user.type(titleField(review), "Four strokes, explained")
    expect(api.edits).toEqual([])
    await user.tab()

    await waitFor(() =>
      expect(api.edits).toEqual([{ title: "Four strokes, explained" }])
    )
    expect(await within(review).findByText("Saved")).toBeTruthy()
    expect(titleField(review)).toHaveProperty(
      "value",
      "Four strokes, explained"
    )
  })

  it("saves the privacy choice at once", async () => {
    const { api, user, review } = await openReviewOf(samplePost())

    await user.click(within(review).getByRole("radio", { name: "Unlisted" }))

    await waitFor(() => expect(api.edits).toEqual([{ privacy: "unlisted" }]))
  })

  it("sends nothing when the owner leaves a field without changing it", async () => {
    const { api, user, review } = await openReviewOf(samplePost())
    await user.click(titleField(review))
    await user.tab()
    await act(async () => {
      await delay(30)
    })
    expect(api.edits).toEqual([])
  })

  it("doesn't send a title the server would refuse, and says why next to the field", async () => {
    const { api, user, review } = await openReviewOf(samplePost())

    await user.clear(titleField(review))
    await user.tab()

    expect(within(review).getByText("The title can't be empty.")).toBeTruthy()
    expect(titleField(review).getAttribute("aria-invalid")).toBe("true")
    expect(api.edits).toEqual([])
  })

  it("doesn't send < or >, and an over-long title doesn't hold back another field", async () => {
    const { api, user, review } = await openReviewOf(samplePost())

    await user.click(descriptionField(review))
    await user.paste("1 < 2")
    await user.click(titleField(review))
    await user.paste("x".repeat(101))
    await user.tab()

    expect(
      within(review).getByText("The description can't contain < or >.")
    ).toBeTruthy()
    expect(
      within(review).getByText("The title can be at most 100 characters.")
    ).toBeTruthy()
    expect(within(review).getByText(/\/ 100/).textContent).toMatch(
      /^\d+ \/ 100$/
    )
    expect(api.edits).toEqual([])

    await user.click(within(review).getByRole("radio", { name: "Private" }))
    await waitFor(() => expect(api.edits).toEqual([{ privacy: "private" }]))
  })

  it("says a refused save wasn't saved, keeps what was typed, and never says Saved", async () => {
    const { api, user, review } = await openReviewOf(samplePost())
    api.answerEdit = () =>
      refusal(
        409,
        "This post is no longer a draft, so its text can't be changed."
      )

    await user.type(titleField(review), " now")
    await user.tab()

    const alert = await within(review).findByRole("alert")
    expect(alert.textContent).toContain(
      "This post is no longer a draft, so its text can't be changed."
    )
    expect(alert.textContent).toContain("Not saved")
    expect(titleField(review)).toHaveProperty(
      "value",
      "Why pistons need four strokes now"
    )
    expect(within(review).queryByText("Saved")).toBeNull()
  })

  it("says so, with a way to try again, when Simone can't be reached", async () => {
    const { api, user, review } = await openReviewOf(samplePost())
    api.answerEdit = () => HttpResponse.error()

    await user.type(titleField(review), "!")
    await user.tab()

    const alert = await within(review).findByRole("alert")
    expect(alert.textContent).toContain(
      "Not saved. Couldn't reach Simone, try again. What you typed is still here."
    )
    api.answerEdit = () => undefined
    await user.click(
      within(review).getByRole("button", { name: "Try saving again" })
    )
    await waitFor(() => expect(api.edits).toHaveLength(2))
    expect(await within(review).findByText("Saved")).toBeTruthy()
    expect(within(review).queryByRole("alert")).toBeNull()
  })

  it("sends one save at a time, and the last change wins", async () => {
    const { api, user, review } = await openReviewOf(samplePost())
    let inFlight = 0
    let mostAtOnce = 0
    api.answerEdit = async () => {
      inFlight += 1
      mostAtOnce = Math.max(mostAtOnce, inFlight)
      await delay(80)
      inFlight -= 1
      return undefined
    }

    await user.type(titleField(review), "A")
    await user.tab() // first save starts, and is slow
    await user.click(descriptionField(review))
    await user.type(descriptionField(review), "B")
    await user.click(within(review).getByRole("radio", { name: "Unlisted" }))
    await user.click(within(review).getByRole("radio", { name: "Private" }))

    await waitFor(() => expect(api.post?.privacy).toBe("private"), {
      timeout: 3000,
    })
    expect(mostAtOnce).toBe(1)
    const last = api.edits[api.edits.length - 1]
    expect(last?.privacy).toBe("private")
    expect(api.post?.title).toBe("Why pistons need four strokesA")
    expect(api.post?.description).toContain("B")
  })

  it("never overwrites a field being changed when the post is read again", async () => {
    const { api, user, review, queryClient } = await openReviewOf(samplePost())

    await user.type(titleField(review), " typed")
    // Another tab changed the title meanwhile; the panel reads the post again.
    api.post = samplePost({ title: "Changed elsewhere" })
    await act(async () => {
      await queryClient.invalidateQueries({ queryKey: postQueryKey("b_1") })
    })

    expect(titleField(review)).toHaveProperty(
      "value",
      "Why pistons need four strokes typed"
    )
    // A field that wasn't touched does follow the refresh.
    api.post = samplePost({
      title: "Changed elsewhere",
      description: "From elsewhere",
    })
    await act(async () => {
      await queryClient.invalidateQueries({ queryKey: postQueryKey("b_1") })
    })
    await waitFor(() =>
      expect(descriptionField(review)).toHaveProperty("value", "From elsewhere")
    )
    expect(titleField(review)).toHaveProperty(
      "value",
      "Why pistons need four strokes typed"
    )
  })

  it("saves when the panel is closed with the keyboard", async () => {
    const { api, user, review } = await openReviewOf(samplePost())
    await user.type(titleField(review), "?")

    await user.keyboard("{Escape}")

    await waitFor(() =>
      expect(api.edits).toEqual([{ title: "Why pistons need four strokes?" }])
    )
  })

  it("saves about a second after the last keystroke, without leaving the field", async () => {
    const { api, user, review } = await openReviewOf(samplePost())

    await user.type(titleField(review), "!")
    expect(api.edits).toEqual([])
    await waitFor(
      () =>
        expect(api.edits).toEqual([
          { title: "Why pistons need four strokes!" },
        ]),
      { timeout: 3000 }
    )
    expect(await within(review).findByText("Saved")).toBeTruthy()
  })

  it("doesn't save again by itself after a failed save, until the owner types", async () => {
    const { api, user, review } = await openReviewOf(samplePost())
    api.answerEdit = () => HttpResponse.error()

    await user.type(titleField(review), "!")
    await within(review).findByRole("alert", {}, { timeout: 3000 })
    expect(api.edits).toHaveLength(1)
    await act(async () => {
      await delay(1500)
    })
    expect(api.edits).toHaveLength(1)

    api.answerEdit = () => undefined
    await user.type(titleField(review), "?")
    await waitFor(() => expect(api.edits).toHaveLength(2), { timeout: 3000 })
  })

  it("keeps the routine Saved and Saving… out of live regions, but the failure is an alert", async () => {
    const { api, user, review } = await openReviewOf(samplePost())
    await user.type(titleField(review), "!")
    await user.tab()
    const saved = await within(review).findByText("Saved")
    expect(saved.closest('[role="status"], [aria-live]')).toBeNull()

    api.answerEdit = () => HttpResponse.error()
    await user.type(titleField(review), "?")
    await user.tab()
    expect(await within(review).findByRole("alert")).toBeTruthy()
  })

  it("saves a change still waiting for its pause when the panel goes away", async () => {
    const { api, user, review, unmount } = await openReviewOf(samplePost())
    await user.type(titleField(review), "!")
    unmount()
    await waitFor(() =>
      expect(api.edits).toEqual([{ title: "Why pistons need four strokes!" }])
    )
  })

  it("saves before going back to the topic, and stays when the save fails", async () => {
    const { api, user, review } = await openReviewOf(samplePost())
    api.answerEdit = () =>
      refusal(400, "The title can be at most 100 characters.")
    await user.type(titleField(review), "!")
    await user.click(
      within(review).getByRole("button", { name: "Back to the topic" })
    )

    expect(
      await within(review).findByRole("group", {
        name: "Leave without saving?",
      })
    ).toBeTruthy()
    expect(screen.queryByRole("dialog", { name: VIDEO_TOPIC })).toBeNull()

    await user.click(
      within(review).getByRole("button", { name: "Keep editing" })
    )
    api.answerEdit = () => undefined
    await user.click(
      within(review).getByRole("button", { name: "Back to the topic" })
    )
    expect(
      await screen.findByRole("dialog", { name: VIDEO_TOPIC })
    ).toBeTruthy()
    expect(api.post?.title).toBe("Why pistons need four strokes!")
  })

  it("ignores a save's answer that arrives for another video", async () => {
    serveFinishedVideoBoard({}, { withOtherVideo: true })
    const api = servePost(samplePost())
    const othersOwnPost = samplePost({ title: "The other video's own title" })
    api.setPostOf(OTHER_VIDEO_ID, othersOwnPost)
    api.answerEdit = async () => {
      await delay(150)
      return undefined
    }
    const user = userEvent.setup()
    const { queryClient } = renderWithQuery(
      <BoardPage sendTabTo={() => undefined} />
    )
    await user.click(
      await screen.findByRole("button", { name: new RegExp(VIDEO_TOPIC) })
    )
    const topic = await screen.findByRole("dialog", { name: VIDEO_TOPIC })
    await user.click(
      await within(topic).findByRole("button", { name: "Publish" })
    )
    const review = await screen.findByRole("dialog", { name: REVIEW_NAME })
    await within(review).findByRole("textbox", { name: "Title" })
    await user.type(titleField(review), " edited")
    await user.tab() // the save starts and is slow

    await user.keyboard("{Escape}")
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
    await user.click(
      await screen.findByRole("button", { name: new RegExp(OTHER_VIDEO_TOPIC) })
    )
    const other = await screen.findByRole("dialog", { name: OTHER_VIDEO_TOPIC })
    await user.click(
      await within(other).findByRole("button", { name: "Publish" })
    )
    const otherReview = await screen.findByRole("dialog", { name: REVIEW_NAME })
    await within(otherReview).findByRole("textbox", { name: "Title" })

    // The other video shows its own post, not the first video's saved one.
    expect(titleField(otherReview)).toHaveProperty(
      "value",
      "The other video's own title"
    )
    expect(within(otherReview).queryByText("Saved")).toBeNull()
    expect(api.editedBriefIds).toEqual([VIDEO_ID])
    expect(api.postOf(VIDEO_ID)?.title).toBe(
      "Why pistons need four strokes edited"
    )
    expect(api.postOf(OTHER_VIDEO_ID)).toEqual(othersOwnPost)
    expect(
      queryClient.getQueryData<PostOut>(postQueryKey(OTHER_VIDEO_ID))?.title
    ).toBe("The other video's own title")
  })

  it("never lets an older save's answer overwrite a newer post, so the new draft still appears", async () => {
    const { api, user, review, queryClient } = await openReviewOf(samplePost())
    const saveAnswer = holdUntilReleased()
    api.answerEdit = async () => {
      await saveAnswer.released
      return HttpResponse.json(samplePost({ title: "Old text, saved" }))
    }
    await user.type(titleField(review), "!")
    await user.tab() // the save is sent and waits

    // Meanwhile a new draft began, and the panel read the post again.
    api.post = samplePost({ draft_status: "writing" })
    await act(async () => {
      await queryClient.invalidateQueries({ queryKey: postQueryKey(VIDEO_ID) })
    })
    await within(review).findByText("Writing…")

    saveAnswer.release()
    await act(async () => {
      await delay(80)
    })
    expect(within(review).getByText("Writing…")).toBeTruthy()
    expect(queryClient.getQueryData<PostOut>(postQueryKey(VIDEO_ID))).toEqual(
      samplePost({ draft_status: "writing" })
    )

    api.post = samplePost({ title: "The new draft" })
    await act(async () => {
      await queryClient.invalidateQueries({ queryKey: postQueryKey(VIDEO_ID) })
    })
    await waitFor(() =>
      expect(titleField(review)).toHaveProperty("value", "The new draft")
    )
  })
})
