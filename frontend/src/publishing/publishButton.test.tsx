import { act, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { delay, HttpResponse } from "msw"
import { afterEach, describe, expect, it, vi } from "vitest"

import { REQUEST_TIMEOUT_MS } from "@/api/timeout"
import { BoardPage } from "@/board/BoardPage"
import {
  cardDelivery,
  SAMPLE_INSTAGRAM_ADDRESS,
  samplePost,
} from "@/mocks/fixtures"
import { advance } from "@/test/fakeTime"
import { renderWithQuery } from "@/test/renderBoard"
import {
  OTHER_VIDEO_TOPIC,
  refusal,
  serveFinishedVideoBoard,
  servePost,
  VIDEO_TOPIC,
  VIDEO_ID,
} from "@/test/servePost"

afterEach(() => {
  vi.useRealTimers()
})

async function openVideoPanel() {
  const user = userEvent.setup()
  renderWithQuery(<BoardPage />)
  await user.click(
    await screen.findByRole("button", { name: new RegExp(VIDEO_TOPIC) })
  )
  const panel = await screen.findByRole("dialog", { name: VIDEO_TOPIC })
  const publish = await within(panel).findByRole("button", { name: "Publish" })
  return { user, panel, publish }
}

describe("the Publish button", () => {
  it("stays until every platform has the video, with one line per platform it was sent to", async () => {
    serveFinishedVideoBoard({
      deliveries: [
        cardDelivery(),
        cardDelivery({
          platform: "instagram",
          status: "failed",
          address: null,
          failure_reason: "Instagram didn't accept the video.",
        }),
      ],
    })
    servePost(null)
    const { panel } = await openVideoPanel()
    expect(within(panel).getByRole("link", { name: /^YouTube/ })).toBeTruthy()
    expect(
      within(panel).getByText(
        "Not posted to Instagram. Instagram didn't accept the video."
      )
    ).toBeTruthy()
  })

  it("is gone once every platform has the video", async () => {
    serveFinishedVideoBoard({
      deliveries: [
        cardDelivery(),
        cardDelivery({
          platform: "instagram",
          address: SAMPLE_INSTAGRAM_ADDRESS,
        }),
      ],
    })
    const user = userEvent.setup()
    renderWithQuery(<BoardPage />)
    await user.click(
      await screen.findByRole("button", { name: new RegExp(VIDEO_TOPIC) })
    )
    const panel = await screen.findByRole("dialog", { name: VIDEO_TOPIC })
    expect(
      await within(panel).findByRole("link", { name: /^Instagram/ })
    ).toHaveProperty("href", SAMPLE_INSTAGRAM_ADDRESS)
    expect(within(panel).queryByRole("button", { name: "Publish" })).toBeNull()
  })

  it("is on a finished video's panel, also when its file was moved", async () => {
    serveFinishedVideoBoard()
    servePost(null)
    const { publish } = await openVideoPanel()
    expect(publish).toBeTruthy()
  })

  it("opens the review panel when the post is ready", async () => {
    serveFinishedVideoBoard()
    const api = servePost(null)
    api.answerOpen = () => {
      api.post = samplePost({ draft_status: "writing" })
      return HttpResponse.json({ outcome: "ready" })
    }
    const { user, publish } = await openVideoPanel()

    await user.click(publish)

    const review = await screen.findByRole("dialog", { name: "Review post" })
    expect(review).toBeTruthy()
    expect(api.openedBriefIds).toEqual([VIDEO_ID])
  })

  it("can't be pressed twice while it is being checked", async () => {
    serveFinishedVideoBoard()
    const api = servePost(null)
    const original = api.answerOpen
    api.answerOpen = async (briefId) => {
      await delay(100)
      return original(briefId)
    }
    const { user, publish } = await openVideoPanel()

    await user.dblClick(publish)
    expect(publish).toHaveProperty("disabled", true)
    await screen.findByRole("dialog", { name: "Review post" })
    expect(api.openedBriefIds).toHaveLength(1)
  })

  it.each([
    [409, "This brief has no finished video yet."],
    [503, "The server is shutting down. Try again once it is back."],
    [400, "That board address isn't allowed."],
  ])(
    "shows the server's sentence for a %i refusal: %s",
    async (status, sentence) => {
      serveFinishedVideoBoard()
      const api = servePost(null)
      api.answerOpen = () => refusal(status, sentence)
      const { user, panel, publish } = await openVideoPanel()

      await user.click(publish)

      expect((await within(panel).findByRole("alert")).textContent).toBe(
        sentence
      )
      expect(screen.queryByRole("dialog", { name: "Review post" })).toBeNull()
      expect(publish).toHaveProperty("disabled", false)
    }
  )

  it("says it couldn't reach Simone when nothing answered and no post was made", async () => {
    serveFinishedVideoBoard()
    const api = servePost(null)
    api.answerOpen = () => HttpResponse.error()
    const { user, panel, publish } = await openVideoPanel()

    await user.click(publish)

    expect((await within(panel).findByRole("alert")).textContent).toBe(
      "Couldn't reach Simone, try again"
    )
  })

  it("after a timeout, reads the post, and opens the review when it was made anyway", async () => {
    serveFinishedVideoBoard()
    const api = servePost(null)
    api.answerOpen = async () => {
      api.post = samplePost({ draft_status: "writing" })
      await delay("infinite")
      return HttpResponse.json({ outcome: "ready" })
    }
    const { publish } = await openVideoPanel()

    vi.useFakeTimers({
      toFake: ["setTimeout", "clearTimeout"],
    })
    await act(async () => {
      publish.click()
    })
    await advance(REQUEST_TIMEOUT_MS + 50)
    vi.useRealTimers()

    expect(
      await screen.findByRole("dialog", { name: "Review post" })
    ).toBeTruthy()
    expect(api.postReads).toBeGreaterThan(0)
  }, 30_000)

  it("doesn't open the review over what the owner is looking at when they closed the panel meanwhile", async () => {
    serveFinishedVideoBoard()
    const api = servePost(null)
    const original = api.answerOpen
    api.answerOpen = async (briefId) => {
      await delay(200)
      return original(briefId)
    }
    const { user, publish } = await openVideoPanel()

    await user.click(publish)
    await user.keyboard("{Escape}")
    await act(async () => {
      await delay(400)
    })

    expect(api.openedBriefIds).toHaveLength(1)
    expect(screen.queryByRole("dialog")).toBeNull()
  })

  it("doesn't open the review when the owner opened another card meanwhile", async () => {
    serveFinishedVideoBoard({}, { withOtherVideo: true })
    const api = servePost(null)
    const original = api.answerOpen
    api.answerOpen = async (briefId) => {
      await delay(200)
      return original(briefId)
    }
    const { user, publish } = await openVideoPanel()

    await user.click(publish)
    await user.keyboard("{Escape}")
    await user.click(
      await screen.findByRole("button", { name: new RegExp(OTHER_VIDEO_TOPIC) })
    )
    await act(async () => {
      await delay(400)
    })

    expect(screen.queryByRole("dialog", { name: "Review post" })).toBeNull()
    expect(screen.getByRole("dialog", { name: OTHER_VIDEO_TOPIC })).toBeTruthy()
  })

  it("shows a refusal next to Publish and scrolls it into view when it could be off screen", async () => {
    const scrollIntoView = vi.fn()
    const original = Element.prototype.scrollIntoView
    Element.prototype.scrollIntoView = scrollIntoView
    try {
      serveFinishedVideoBoard()
      const api = servePost(null)
      api.answerOpen = () =>
        refusal(409, "This brief has no finished video yet.")
      const { user, publish } = await openVideoPanel()

      await user.click(publish)

      const alert = await screen.findByRole("alert")
      expect(publish.parentElement?.contains(alert)).toBe(true)
      expect(scrollIntoView).toHaveBeenCalled()
    } finally {
      Element.prototype.scrollIntoView = original
    }
  })
})
