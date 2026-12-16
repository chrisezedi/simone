import { QueryClientProvider } from "@tanstack/react-query"
import { act, screen, waitFor, within } from "@testing-library/react"
import { delay, HttpResponse } from "msw"
import { StrictMode } from "react"
import { afterEach, describe, expect, it, vi } from "vitest"

import { BoardPage } from "@/board/BoardPage"
import { samplePost } from "@/mocks/fixtures"
import { renderWithQuery } from "@/test/renderBoard"
import {
  loginNeeded,
  REVIEW_NAME,
  serveFinishedVideoBoard,
  servePost,
  VIDEO_TOPIC,
} from "@/test/servePost"

afterEach(() => {
  window.history.replaceState(null, "", "/")
})

function comeBackFromGoogle(result: string) {
  window.history.replaceState(null, "", `/?video=b_1&login=${result}&mock=x`)
  serveFinishedVideoBoard()
  const api = servePost(null)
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
    expect(api.openedWith).toEqual([window.location.origin])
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
    expect(api.openedWith).toHaveLength(1)
    expect(screen.queryByRole("dialog")).toBeNull()
  })

  it("never goes back to Google when the login is refused again straight after", async () => {
    const { api, sendTabTo } = comeBackFromGoogle("connected")
    api.answerOpen = () =>
      HttpResponse.json(loginNeeded("https://accounts.google.test/login"))

    const topic = await screen.findByRole("dialog", { name: VIDEO_TOPIC })
    const alert = await within(topic).findByRole("alert")
    expect(alert.textContent).toBe("The login didn't work. Try again.")
    const video = await within(topic).findByLabelText(`Video: ${VIDEO_TOPIC}`)
    expect(
      alert.compareDocumentPosition(video) & Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy()
    expect(sendTabTo).not.toHaveBeenCalled()
    expect(api.openedWith).toHaveLength(1)
    expect(screen.queryByRole("dialog", { name: REVIEW_NAME })).toBeNull()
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
      expect(api.openedWith).toEqual([])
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
      expect(api.openedWith).toEqual([])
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

    expect(api.openedWith).toHaveLength(1)
  })
})
