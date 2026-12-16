import { screen, waitFor, within } from "@testing-library/react"
import { http, HttpResponse } from "msw"
import { describe, expect, it } from "vitest"

import { Board } from "@/board/Board"
import { samplePost } from "@/mocks/fixtures"
import { openReviewOf } from "@/test/openReview"
import { renderWithQuery } from "@/test/renderBoard"
import { server } from "@/test/server"
import { refusal, serveFinishedVideoBoard } from "@/test/servePost"

const ADDRESS = "https://www.youtube.com/shorts/abcDEF12345"
const BUTTON = { name: "Post to @example_channel" }

/** Answers the final button with `answer`, and returns what it was sent. */
function servePosting(answer: () => Response): unknown[] {
  const sent: unknown[] = []
  server.use(
    http.post("*/briefs/:id/post/post-to-youtube", async ({ request }) => {
      sent.push(await request.json())
      return answer()
    })
  )
  return sent
}

describe("Post to @channel", () => {
  it("saves the last change, posts what is on screen once, then says Posting", async () => {
    const { api, user, review } = await openReviewOf(samplePost())
    const sent = servePosting(() => {
      api.post = { ...(api.post ?? samplePost()), status: "posting" }
      return HttpResponse.json(
        { outcome: "posting", login_url: null },
        { status: 202 }
      )
    })
    const title = within(review).getByRole("textbox", { name: "Title" })
    await user.clear(title)
    await user.type(title, "My title")
    await user.dblClick(within(review).getByRole("button", BUTTON))

    expect(await within(review).findByText("Posting to YouTube…")).toBeTruthy()
    expect(sent).toEqual([
      {
        title: "My title",
        description: samplePost().description,
        privacy: "public",
        channel_name: "@example_channel",
        board_address: window.location.origin,
      },
    ])
    expect(api.post?.title).toBe("My title")
    expect(title).toHaveProperty("disabled", true)
    expect(within(review).queryByRole("button", BUTTON)).toBeNull()
  })

  it("shows why Simone refused, and the button can be pressed again", async () => {
    const { user, review } = await openReviewOf(samplePost())
    servePosting(() => refusal(503, "Couldn't reach Google."))
    await user.click(within(review).getByRole("button", BUTTON))
    expect(
      await within(review).findByText("Not posted. Couldn't reach Google.")
    ).toBeTruthy()
    await waitFor(() =>
      expect(within(review).getByRole("button", BUTTON)).toHaveProperty(
        "disabled",
        false
      )
    )
  })

  it("shows the link once posted, and no way to post again", async () => {
    const { review } = await openReviewOf(
      samplePost({ status: "posted", youtube_address: ADDRESS })
    )
    expect(
      within(review).getByRole("link", { name: /YouTube/ })
    ).toHaveProperty("href", ADDRESS)
    expect(within(review).queryByRole("button", BUTTON)).toBeNull()
    expect(
      within(review).queryByRole("button", { name: "Write again" })
    ).toBeNull()
  })
})

describe("the card", () => {
  it("links to the posted video", async () => {
    serveFinishedVideoBoard({ youtube_address: ADDRESS })
    renderWithQuery(<Board />)
    expect(await screen.findByRole("link", { name: /YouTube/ })).toHaveProperty(
      "href",
      ADDRESS
    )
  })

  it("says a video is being posted, or why it wasn't", async () => {
    serveFinishedVideoBoard({ is_posting: true })
    const { unmount } = renderWithQuery(<Board />)
    expect(await screen.findByText("Posting to YouTube…")).toBeTruthy()
    unmount()
    serveFinishedVideoBoard({ posting_failure_reason: "The limit is reached." })
    renderWithQuery(<Board />)
    expect(
      await screen.findByText("Not posted. The limit is reached.")
    ).toBeTruthy()
  })
})
