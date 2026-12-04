import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { onlineManager } from "@tanstack/react-query"
import { http, HttpResponse } from "msw"
import { afterEach, describe, expect, it } from "vitest"

import type { BriefSummaryOut } from "@/api/generated"
import { listDownHandler, listHandler } from "@/mocks/handlers"
import {
  REASONS,
  briefItem,
  briefList,
  failedChecksCard,
  runningCard,
  writingScriptCard,
} from "@/mocks/fixtures"
import { renderWithQuery } from "@/test/renderBoard"
import { server } from "@/test/server"

import { BOARD_POLL_MS } from "./boardQuery"
import { BoardPage } from "./BoardPage"

const existing = [
  briefItem({ id: "b_3", topic: "Octopus brains", card: runningCard(3) }),
  briefItem({ id: "b_2", topic: "Tides", card: runningCard(null) }),
  briefItem({
    id: "b_1",
    topic: "El nino",
    card: failedChecksCard(REASONS.RETIRED, 9),
  }),
]

/** A fake API whose POST adds a running card to the list, as the real one does. */
function serveApi() {
  const items: BriefSummaryOut[] = [...existing]
  const posts: unknown[] = []
  let release: () => void = () => {}
  const held = { hold: false }
  server.use(
    listHandler(() => briefList(items)),
    http.post("*/briefs", async ({ request }) => {
      const body: unknown = await request.json()
      posts.push(body)
      if (held.hold) await new Promise<void>((resolve) => (release = resolve))
      items.unshift(
        briefItem({
          id: `b_${10 + posts.length}`,
          topic: "Volcano lightning",
          card: runningCard(null),
        })
      )
      return HttpResponse.json(
        { id: `b_${10 + posts.length}`, status: "running" },
        { status: 202 }
      )
    })
  )
  return { posts, held, release: () => release() }
}

async function openBox() {
  const user = userEvent.setup()
  await user.click(await screen.findByRole("button", { name: "Add topic" }))
  const box = await screen.findByRole("dialog", { name: "Add a topic" })
  return {
    user,
    box,
    input: within(box).getByRole("textbox", { name: "Topic" }),
  }
}

function sendButton(box: HTMLElement) {
  return within(box).getByRole("button", { name: /^(Add|Adding)/ })
}

describe("Add topic", () => {
  afterEach(() => {
    onlineManager.setOnline(true)
  })

  it("still sends when the browser says it is offline (the API is local)", async () => {
    const api = serveApi()
    renderWithQuery(<BoardPage />)
    await screen.findByText("Octopus brains")
    onlineManager.setOnline(false)
    const { user, box, input } = await openBox()

    await user.type(input, "Volcano lightning")
    await user.click(sendButton(box))
    await waitFor(() => expect(api.posts).toHaveLength(1))
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Add a topic" })).toBeNull()
    )
  })

  it("stays open while sending, so Esc can't hide the answer", async () => {
    const api = serveApi()
    api.held.hold = true
    renderWithQuery(<BoardPage />)
    await screen.findByText("Octopus brains")
    const { user, box, input } = await openBox()

    await user.type(input, "Volcano lightning")
    await user.click(sendButton(box))
    await waitFor(() => expect(api.posts).toHaveLength(1))
    await user.keyboard("{Escape}")
    expect(screen.getByRole("dialog", { name: "Add a topic" })).toBeTruthy()

    api.release()
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Add a topic" })).toBeNull()
    )
  })

  it("greys out Add while the box is empty or holds only spaces", async () => {
    serveApi()
    renderWithQuery(<BoardPage />)
    const { user, box, input } = await openBox()

    expect(sendButton(box)).toHaveProperty("disabled", true)
    await user.type(input, "   ")
    expect(sendButton(box)).toHaveProperty("disabled", true)
    await user.type(input, "Tides")
    expect(sendButton(box)).toHaveProperty("disabled", false)
  })

  it("says how many topics are running now, from the cards on the board", async () => {
    serveApi()
    renderWithQuery(<BoardPage />)
    await screen.findByText("Octopus brains")
    const { box } = await openBox()
    expect(within(box).getByText("2 running now")).toBeTruthy()
  })

  it("counts scripts being written as running too, since they share the same slots", async () => {
    server.use(
      listHandler(() =>
        briefList([
          ...existing,
          briefItem({
            id: "b_4",
            topic: "Honey bees",
            card: writingScriptCard(9),
          }),
        ])
      )
    )
    renderWithQuery(<BoardPage />)
    await screen.findByText("Honey bees")
    const { box } = await openBox()
    expect(within(box).getByText("3 running now")).toBeTruthy()
  })

  it("locks the button while sending, then refreshes the board and closes with the new card on top", async () => {
    const api = serveApi()
    api.held.hold = true
    renderWithQuery(<BoardPage />)
    await screen.findByText("Octopus brains")
    const { user, box, input } = await openBox()

    await user.type(input, "Volcano lightning")
    await user.dblClick(sendButton(box))
    await waitFor(() => expect(api.posts).toHaveLength(1))

    const sending = sendButton(box)
    expect(sending.textContent).toMatch("Adding…")
    expect(sending).toHaveProperty("disabled", true)
    await user.click(sending)
    expect(api.posts).toEqual([{ topic: "Volcano lightning" }])

    api.release()
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Add a topic" })).toBeNull()
    )
    // The box closed only after the refresh, so the new card is already there, on top.
    const researching = screen.getByRole("region", { name: "Researching" })
    const first = within(researching).getAllByRole("article")[0]
    expect(first?.getAttribute("aria-label")).toMatch(/Volcano lightning/)
    expect(within(researching).getAllByText("Waiting to start")).toHaveLength(2)
    expect(api.posts).toHaveLength(1)
  })

  it(
    "closes after a 202 even when the refresh that follows fails, and unlocks for the next topic",
    async () => {
      const api = serveApi()
      server.use(
        http.post("*/briefs", () => {
          // Accepted, then the API goes away before the board refreshes.
          server.use(listDownHandler())
          return HttpResponse.json(
            { id: "b_20", status: "running" },
            { status: 202 }
          )
        })
      )
      renderWithQuery(<BoardPage />)
      await screen.findByText("Octopus brains")
      const { user, box, input } = await openBox()

      await user.type(input, "Volcano lightning")
      await user.click(sendButton(box))
      await waitFor(
        () =>
          expect(
            screen.queryByRole("dialog", { name: "Add a topic" })
          ).toBeNull(),
        { timeout: 4000 }
      )
      expect(api.posts).toHaveLength(0) // the switched handler took the POST

      // Opening the box again finds it reset, not stuck on "Adding…".
      server.use(listHandler(() => briefList(existing)))
      await waitFor(
        () =>
          expect(
            screen.getAllByRole("button", { name: "Add topic" })[0]
          ).toHaveProperty("disabled", false),
        { timeout: BOARD_POLL_MS + 2000 }
      )
      const again = await openBox()
      expect(again.input).toHaveProperty("value", "")
      await again.user.type(again.input, "Tides")
      expect(sendButton(again.box).textContent).toBe("Add")
      expect(sendButton(again.box)).toHaveProperty("disabled", false)
    },
    BOARD_POLL_MS + 8000
  )

  it("sends once when Enter is pressed twice", async () => {
    const api = serveApi()
    api.held.hold = true
    renderWithQuery(<BoardPage />)
    const { user, input } = await openBox()

    await user.type(input, "Volcano lightning{Enter}{Enter}")
    await waitFor(() => expect(api.posts).toHaveLength(1))
    await user.keyboard("{Enter}")
    api.release()
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Add a topic" })).toBeNull()
    )
    expect(api.posts).toHaveLength(1)
  })

  it.each([
    [400, "topic must be 1–200 characters"],
    [503, "server is not running"],
    [503, "server is shutting down"],
  ])(
    "shows the API's words for a %i rejection and keeps the text",
    async (status, error) => {
      serveApi()
      server.use(
        http.post("*/briefs", () => HttpResponse.json({ error }, { status }))
      )
      renderWithQuery(<BoardPage />)
      const { user, box, input } = await openBox()

      await user.type(input, "Volcano lightning")
      await user.click(sendButton(box))

      expect((await within(box).findByRole("alert")).textContent).toBe(error)
      expect(input).toHaveProperty("value", "Volcano lightning")
      expect(screen.getByRole("dialog", { name: "Add a topic" })).toBeTruthy()
      expect(sendButton(box)).toHaveProperty("disabled", false)
    }
  )

  it.each([
    ["no response", () => HttpResponse.error()],
    [
      "a 500",
      () => HttpResponse.json({ error: "internal error" }, { status: 500 }),
    ],
  ])(
    "says it couldn't reach Simone on %s and keeps the text",
    async (_name, answer) => {
      serveApi()
      server.use(http.post("*/briefs", answer))
      renderWithQuery(<BoardPage />)
      const { user, box, input } = await openBox()

      await user.type(input, "Volcano lightning")
      await user.click(sendButton(box))

      expect((await within(box).findByRole("alert")).textContent).toBe(
        "Couldn't reach Simone, try again"
      )
      expect(input).toHaveProperty("value", "Volcano lightning")
    }
  )

  it("clears the message once the text changes", async () => {
    serveApi()
    server.use(
      http.post("*/briefs", () =>
        HttpResponse.json({ error: "server is not running" }, { status: 503 })
      )
    )
    renderWithQuery(<BoardPage />)
    const { user, box, input } = await openBox()
    await user.type(input, "Volcano lightning")
    await user.click(sendButton(box))
    await within(box).findByRole("alert")

    await user.type(input, "!")
    expect(within(box).queryByRole("alert")).toBeNull()
  })

  it("opens from the empty Researching column too", async () => {
    server.use(listHandler(briefList([])))
    renderWithQuery(<BoardPage />)
    const researching = await screen.findByRole("region", {
      name: "Researching",
    })
    await within(researching).findByText("No topics yet")
    const user = userEvent.setup()
    await user.click(
      within(researching).getByRole("button", { name: "Add topic" })
    )
    expect(
      await screen.findByRole("dialog", { name: "Add a topic" })
    ).toBeTruthy()
  })

  it("can't be opened while the board can't reach Simone", async () => {
    server.use(listDownHandler())
    renderWithQuery(<BoardPage />)
    await screen.findByText("Couldn't reach Simone", {}, { timeout: 4000 })
    expect(screen.getByRole("button", { name: "Add topic" })).toHaveProperty(
      "disabled",
      true
    )
  })
})
