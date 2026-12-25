import { QueryClientProvider } from "@tanstack/react-query"
import { act, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { delay } from "msw"
import { StrictMode } from "react"
import { afterEach, describe, expect, it, vi } from "vitest"

import type { PostOut } from "@/api/generated"
import { BoardPage } from "@/board/BoardPage"
import {
  instagramPostAccount,
  samplePost,
  youTubePostAccount,
} from "@/mocks/fixtures"
import { renderWithQuery } from "@/test/renderBoard"
import {
  refusal,
  REVIEW_NAME,
  serveFinishedVideoBoard,
  servePost,
  VIDEO_ID,
  VIDEO_TOPIC,
} from "@/test/servePost"

afterEach(() => {
  window.history.replaceState(null, "", "/")
  window.sessionStorage.clear()
})

const TICKS_KEY = "simone:ticks-during-login:b_1"

async function ticksShown() {
  const review = await screen.findByRole("dialog", { name: REVIEW_NAME })
  const boxes = await within(review).findAllByRole("checkbox")
  return boxes.map((box) =>
    box instanceof HTMLInputElement ? box.checked : null
  )
}

const LOGGED_IN_SENTENCE =
  "You're logged in to YouTube. Nothing has been posted yet: press Post when you're ready."
const INSTAGRAM_TICK = { name: /^Instagram/ }

function comeBackFromGoogle(result: string, post: PostOut | null = null) {
  window.history.replaceState(null, "", `/?video=b_1&login=${result}&mock=x`)
  serveFinishedVideoBoard()
  const api = servePost(post)
  const sendTabTo = vi.fn()
  const rendered = renderWithQuery(
    <StrictMode>
      <BoardPage sendTabTo={sendTabTo} />
    </StrictMode>
  )
  return { api, sendTabTo, ...rendered }
}

describe("coming back from Google to a video", () => {
  it("opens the video and carries on to its review, asking Simone once even under StrictMode", async () => {
    const { api, sendTabTo } = comeBackFromGoogle("connected")

    expect(
      await screen.findByRole("dialog", { name: REVIEW_NAME })
    ).toBeTruthy()
    expect(api.openedBriefIds).toEqual([VIDEO_ID])
    expect(sendTabTo).not.toHaveBeenCalled()
    expect(window.location.search).toBe("?mock=x")
  })

  it("starts at the review's heading when the sheet opens straight onto it", async () => {
    comeBackFromGoogle("connected")

    const review = await screen.findByRole("dialog", { name: REVIEW_NAME })
    const heading = within(review).getByRole("heading", { name: "Review post" })
    await waitFor(() => expect(document.activeElement).toBe(heading))
  })

  it("doesn't carry on again after a reload, because the address is clean", async () => {
    const { api, unmount } = comeBackFromGoogle("connected")
    await screen.findByRole("dialog", { name: REVIEW_NAME })
    unmount()

    renderWithQuery(
      <StrictMode>
        <BoardPage sendTabTo={() => undefined} />
      </StrictMode>
    )
    await screen.findByRole("button", { name: new RegExp(VIDEO_TOPIC) })
    expect(api.openedBriefIds).toHaveLength(1)
    expect(screen.queryByRole("dialog")).toBeNull()
  })

  it("brings back the same ticks, forgets them, and posts nothing by itself", async () => {
    window.sessionStorage.setItem(
      TICKS_KEY,
      JSON.stringify({ youtube: { ticked: false, sawWarning: false } })
    )
    const { api, unmount } = comeBackFromGoogle("connected")

    expect(await ticksShown()).toEqual([false, true])
    expect(window.sessionStorage.getItem(TICKS_KEY)).toBeNull()
    await act(async () => {
      await delay(50)
    })
    expect(api.sent).toEqual([])
    unmount()
  })

  it("says near Post that nothing is posted yet, until Post is pressed", async () => {
    comeBackFromGoogle("connected", samplePost())
    const review = await screen.findByRole("dialog", { name: REVIEW_NAME })
    const said = await within(review).findByText(LOGGED_IN_SENTENCE)
    expect(said.getAttribute("role")).toBe("status")
    const post = within(review).getByRole("button", { name: "Post" })
    expect(said.parentElement?.contains(post)).toBe(true)

    await userEvent.click(within(review).getByRole("checkbox", INSTAGRAM_TICK))
    expect(within(review).getByText(LOGGED_IN_SENTENCE)).toBeTruthy()

    await userEvent.click(post)
    await within(review).findByText("Posting to YouTube…")
    expect(within(review).queryByText(LOGGED_IN_SENTENCE)).toBeNull()
  })

  it.each([
    instagramPostAccount({
      delivery_status: "posted",
      address: "https://www.instagram.com/reel/abc/",
    }),
    instagramPostAccount({
      delivery_status: "failed",
      failure_reason:
        "Instagram didn't clearly say whether the video was posted, so it may already be there.",
    }),
  ])(
    "doesn't claim nothing was posted when Instagram $delivery_status earlier",
    async (instagram) => {
      comeBackFromGoogle(
        "connected",
        samplePost({ accounts: [youTubePostAccount(), instagram] })
      )
      const review = await screen.findByRole("dialog", { name: REVIEW_NAME })
      const said = await within(review).findByText(
        "You're logged in to YouTube. Press Post when you're ready."
      )
      expect(said.getAttribute("role")).toBe("status")
      expect(within(review).queryByText(/Nothing has been posted/)).toBeNull()
    }
  )

  it("doesn't say so after a cancelled login", async () => {
    comeBackFromGoogle("cancelled", samplePost())
    const topic = await screen.findByRole("dialog", { name: VIDEO_TOPIC })
    await userEvent.click(
      await within(topic).findByRole("button", { name: "Publish" })
    )
    const review = await screen.findByRole("dialog", { name: REVIEW_NAME })
    await within(review).findByRole("button", { name: "Post" })
    expect(within(review).queryByText(LOGGED_IN_SENTENCE)).toBeNull()
  })

  it("doesn't say so again when the owner leaves the review and comes back", async () => {
    comeBackFromGoogle("connected", samplePost())
    const review = await screen.findByRole("dialog", { name: REVIEW_NAME })
    await within(review).findByText(LOGGED_IN_SENTENCE)
    await userEvent.click(
      within(review).getByRole("button", { name: "Back to the topic" })
    )
    const topic = await screen.findByRole("dialog", { name: VIDEO_TOPIC })
    await userEvent.click(
      await within(topic).findByRole("button", { name: "Publish" })
    )
    const again = await screen.findByRole("dialog", { name: REVIEW_NAME })
    await within(again).findByRole("button", { name: "Post" })
    expect(within(again).queryByText(LOGGED_IN_SENTENCE)).toBeNull()
  })

  it("brings Instagram back unticked when the ticks can't be read", async () => {
    window.sessionStorage.setItem(TICKS_KEY, "{broken")
    const { api } = comeBackFromGoogle("connected")
    expect(await ticksShown()).toEqual([true, false])
    expect(api.sent).toEqual([])
  })

  it("never ticks an account that can't be posted to any more", async () => {
    window.sessionStorage.setItem(
      TICKS_KEY,
      JSON.stringify({ instagram: { ticked: true, sawWarning: false } })
    )
    window.history.replaceState(null, "", "/?video=b_1&login=connected")
    serveFinishedVideoBoard()
    servePost(
      samplePost({
        accounts: [
          youTubePostAccount(),
          instagramPostAccount({ cannot_post_reason: "The file is gone" }),
        ],
      })
    )
    renderWithQuery(<BoardPage sendTabTo={() => undefined} />)
    expect(await ticksShown()).toEqual([true, false])
  })

  it("brings the ticks back too when the login was cancelled and Publish is pressed", async () => {
    window.sessionStorage.setItem(
      TICKS_KEY,
      JSON.stringify({ instagram: { ticked: false, sawWarning: false } })
    )
    comeBackFromGoogle("cancelled")
    const topic = await screen.findByRole("dialog", { name: VIDEO_TOPIC })
    ;(await within(topic).findByRole("button", { name: "Publish" })).click()
    expect(await ticksShown()).toEqual([true, false])
    expect(window.sessionStorage.getItem(TICKS_KEY)).toBeNull()
  })

  it("brings the ticks back too when the owner left Google's page another way and presses Publish", async () => {
    window.sessionStorage.setItem(
      TICKS_KEY,
      JSON.stringify({ instagram: { ticked: false, sawWarning: false } })
    )
    serveFinishedVideoBoard()
    servePost(null)
    renderWithQuery(
      <StrictMode>
        <BoardPage sendTabTo={() => undefined} />
      </StrictMode>
    )
    ;(
      await screen.findByRole("button", { name: new RegExp(VIDEO_TOPIC) })
    ).click()
    const topic = await screen.findByRole("dialog", { name: VIDEO_TOPIC })
    ;(await within(topic).findByRole("button", { name: "Publish" })).click()
    expect(await ticksShown()).toEqual([true, false])
    expect(window.sessionStorage.getItem(TICKS_KEY)).toBeNull()
  })

  it("says why at the top of the video's panel when Simone can't open the post", async () => {
    window.history.replaceState(null, "", "/?video=b_1&login=connected")
    serveFinishedVideoBoard()
    servePost(null).answerOpen = () =>
      refusal(409, "This brief has no finished video yet.")
    renderWithQuery(<BoardPage sendTabTo={() => undefined} />)

    const topic = await screen.findByRole("dialog", { name: VIDEO_TOPIC })
    const alert = await within(topic).findByRole("alert")
    expect(alert.textContent).toBe("This brief has no finished video yet.")
    const video = await within(topic).findByLabelText(`Video: ${VIDEO_TOPIC}`)
    expect(
      alert.compareDocumentPosition(video) & Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy()
  })

  it.each([
    ["cancelled", "Login cancelled"],
    ["permission_missing", "Simone needs both boxes ticked. Log in again."],
    [
      "no_channel",
      "That Google account has no YouTube channel. Log in with one that does.",
    ],
    [
      "google_unreachable",
      "Couldn't reach Google. Check your internet and try again.",
    ],
  ])(
    "for %s, opens the video with that sentence and makes nothing",
    async (result, sentence) => {
      const { api } = comeBackFromGoogle(result)

      const topic = await screen.findByRole("dialog", { name: VIDEO_TOPIC })
      const said = await within(topic).findByText(sentence)
      expect(said).toBeTruthy()
      // Above the video, so it is seen without scrolling; announced as a status or an alert.
      const video = await within(topic).findByLabelText(`Video: ${VIDEO_TOPIC}`)
      expect(
        said.compareDocumentPosition(video) & Node.DOCUMENT_POSITION_FOLLOWING
      ).toBeTruthy()
      expect(["status", "alert"]).toContain(said.getAttribute("role"))
      expect(api.openedBriefIds).toEqual([])
      expect(api.post).toBeNull()
      await waitFor(() => expect(window.location.search).toBe("?mock=x"))
    }
  )

  it.each(["other_channel", "something_new"])(
    "for %s, opens the video with nothing said and makes nothing",
    async (result) => {
      const { api } = comeBackFromGoogle(result)

      const topic = await screen.findByRole("dialog", { name: VIDEO_TOPIC })
      await within(topic).findByRole("button", { name: "Publish" })
      expect(within(topic).queryByRole("alert")).toBeNull()
      expect(api.openedBriefIds).toEqual([])
      expect(window.location.search).toBe("?mock=x")
    }
  )

  it("keeps the review's text when the draft was already written", async () => {
    window.history.replaceState(null, "", "/?video=b_1&login=connected")
    serveFinishedVideoBoard()
    servePost(samplePost({ title: "Kept title" }))
    renderWithQuery(<BoardPage sendTabTo={() => undefined} />)
    const review = await screen.findByRole("dialog", { name: REVIEW_NAME })
    expect(
      await within(review).findByRole("textbox", { name: "Title" })
    ).toHaveProperty("value", "Kept title")
  })

  it("carries on after the login once, even when the board page is drawn again with other callbacks", async () => {
    window.history.replaceState(null, "", "/?video=b_1&login=connected")
    serveFinishedVideoBoard()
    const api = servePost(null)
    const { rerender, queryClient } = renderWithQuery(
      <BoardPage sendTabTo={() => undefined} />
    )
    await screen.findByRole("dialog", { name: REVIEW_NAME })

    rerender(
      <QueryClientProvider client={queryClient}>
        <BoardPage sendTabTo={() => undefined} />
      </QueryClientProvider>
    )
    await act(async () => {
      await delay(100)
    })

    expect(api.openedBriefIds).toHaveLength(1)
  })
})
