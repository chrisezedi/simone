import { act, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { delay, HttpResponse } from "msw"
import { afterEach, describe, expect, it, vi } from "vitest"

import { PUBLISH_WAIT_MS } from "@/api/postDraft"
import { BoardPage } from "@/board/BoardPage"
import { samplePost } from "@/mocks/fixtures"
import { GOOGLE_TRIP_STOPPED_WAIT_MS } from "./useCreatePublishFlow"
import { advance } from "@/test/fakeTime"
import { renderWithQuery } from "@/test/renderBoard"
import {
  loginNeeded,
  OTHER_VIDEO_TOPIC,
  refusal,
  serveFinishedVideoBoard,
  servePost,
  VIDEO_TOPIC,
} from "@/test/servePost"

afterEach(() => {
  vi.useRealTimers()
})

async function openVideoPanel(sendTabTo: (address: string) => void = vi.fn()) {
  const user = userEvent.setup()
  renderWithQuery(<BoardPage sendTabTo={sendTabTo} />)
  await user.click(
    await screen.findByRole("button", { name: new RegExp(VIDEO_TOPIC) })
  )
  const panel = await screen.findByRole("dialog", { name: VIDEO_TOPIC })
  const publish = await within(panel).findByRole("button", { name: "Publish" })
  return { user, panel, publish }
}

describe("the Publish button", () => {
  it("is on a finished video's panel, also when its file was moved", async () => {
    serveFinishedVideoBoard()
    servePost(null)
    const { publish } = await openVideoPanel()
    expect(publish).toBeTruthy()
  })

  it("opens the review panel when the post is ready, telling Simone the board's address", async () => {
    serveFinishedVideoBoard()
    const api = servePost(null)
    api.answerOpen = () => {
      api.post = samplePost({ draft_status: "writing" })
      return HttpResponse.json({ outcome: "ready", login_url: null })
    }
    const { user, publish } = await openVideoPanel()

    await user.click(publish)

    const review = await screen.findByRole("dialog", { name: "Review post" })
    expect(review).toBeTruthy()
    expect(api.openedWith).toEqual([window.location.origin])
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
    expect(api.openedWith).toHaveLength(1)
  })

  it("goes to Google's login in the same tab when the login is needed, and makes no review", async () => {
    serveFinishedVideoBoard()
    const api = servePost(null)
    api.answerOpen = () =>
      HttpResponse.json(loginNeeded("https://accounts.google.test/login?x=1"))
    const sendTabTo = vi.fn()
    const { user, publish } = await openVideoPanel(sendTabTo)

    await user.click(publish)

    await vi.waitFor(() =>
      expect(sendTabTo).toHaveBeenCalledWith(
        "https://accounts.google.test/login?x=1"
      )
    )
    expect(screen.queryByRole("dialog", { name: "Review post" })).toBeNull()
    // The tab is on its way, so the button stays off.
    expect(publish).toHaveProperty("disabled", true)
  })

  it("doesn't follow a login address that isn't a web address", async () => {
    serveFinishedVideoBoard()
    const api = servePost(null)
    api.answerOpen = () => HttpResponse.json(loginNeeded("javascript:alert(1)"))
    const sendTabTo = vi.fn()
    const { user, panel, publish } = await openVideoPanel(sendTabTo)

    await user.click(publish)

    expect(await within(panel).findByRole("alert")).toBeTruthy()
    expect(sendTabTo).not.toHaveBeenCalled()
    expect(publish).toHaveProperty("disabled", false)
  })

  it.each([
    [409, "This brief has no finished video yet."],
    [409, "YOUTUBE_CLIENT_ID is missing from .env."],
    [503, "Couldn't reach Google. Check your internet and try again."],
    [503, "Google doesn't accept Simone's YouTube keys."],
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
      return HttpResponse.json({ outcome: "ready", login_url: null })
    }
    const { publish } = await openVideoPanel()

    vi.useFakeTimers({
      toFake: ["setTimeout", "clearTimeout"],
    })
    await act(async () => {
      publish.click()
    })
    await advance(PUBLISH_WAIT_MS + 50)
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

    expect(api.openedWith).toHaveLength(1)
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
      api.answerOpen = () => refusal(409, "YOUTUBE_CLIENT_ID is missing.")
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

describe("a login needed answer that arrives late", () => {
  const LOGIN_URL = "https://accounts.google.test/login?x=1"

  function answerLoginNeededAfterAWhile(api: ReturnType<typeof servePost>) {
    api.answerOpen = async () => {
      await delay(200)
      return HttpResponse.json(loginNeeded(LOGIN_URL))
    }
  }

  it("doesn't leave for Google when the owner closed the video's panel meanwhile, and says so when it is opened again", async () => {
    serveFinishedVideoBoard()
    answerLoginNeededAfterAWhile(servePost(null))
    const sendTabTo = vi.fn()
    const { user, publish } = await openVideoPanel(sendTabTo)

    await user.click(publish)
    await user.keyboard("{Escape}")
    await act(async () => {
      await delay(400)
    })
    expect(sendTabTo).not.toHaveBeenCalled()

    await user.click(
      await screen.findByRole("button", { name: new RegExp(VIDEO_TOPIC) })
    )
    const panel = await screen.findByRole("dialog", { name: VIDEO_TOPIC })
    expect(
      await within(panel).findByText(
        "Simone needs you to log in to Google again. Press Publish to do that."
      )
    ).toBeTruthy()
    expect(
      within(panel).getByRole("button", { name: "Publish" })
    ).toHaveProperty("disabled", false)
  })

  it("doesn't leave for Google while Add topic is open with half a topic typed", async () => {
    serveFinishedVideoBoard()
    answerLoginNeededAfterAWhile(servePost(null))
    const sendTabTo = vi.fn()
    const { user, publish } = await openVideoPanel(sendTabTo)

    await user.click(publish)
    await user.keyboard("{Escape}")
    const [addTopic] = await screen.findAllByRole("button", {
      name: "Add topic",
    })
    if (addTopic === undefined) throw new Error("no Add topic button")
    await user.click(addTopic)
    const box = await screen.findByRole("dialog", { name: "Add a topic" })
    await user.type(within(box).getByRole("textbox"), "Half a topic")
    await act(async () => {
      await delay(400)
    })

    expect(sendTabTo).not.toHaveBeenCalled()
    expect(within(box).getByRole("textbox")).toHaveProperty(
      "value",
      "Half a topic"
    )
  })

  it("doesn't leave for Google when the owner opened another video meanwhile", async () => {
    serveFinishedVideoBoard({}, { withOtherVideo: true })
    answerLoginNeededAfterAWhile(servePost(null))
    const sendTabTo = vi.fn()
    const { user, publish } = await openVideoPanel(sendTabTo)

    await user.click(publish)
    await user.keyboard("{Escape}")
    await user.click(
      await screen.findByRole("button", { name: new RegExp(OTHER_VIDEO_TOPIC) })
    )
    await act(async () => {
      await delay(400)
    })

    expect(sendTabTo).not.toHaveBeenCalled()
  })

  it("turns Publish on again when the trip to Google was stopped before the page left", async () => {
    serveFinishedVideoBoard()
    const api = servePost(null)
    api.answerOpen = () => HttpResponse.json(loginNeeded(LOGIN_URL))
    const sendTabTo = vi.fn() // leaves the page where it is, as a stopped trip does
    const { publish } = await openVideoPanel(sendTabTo)

    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] })
    await act(async () => {
      publish.click()
    })
    await advance(100)
    expect(sendTabTo).toHaveBeenCalledWith(LOGIN_URL)
    expect(publish).toHaveProperty("disabled", true)

    await advance(GOOGLE_TRIP_STOPPED_WAIT_MS)
    vi.useRealTimers()

    expect(publish).toHaveProperty("disabled", false)
  }, 30_000)
})
