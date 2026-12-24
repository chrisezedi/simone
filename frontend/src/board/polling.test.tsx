import { act, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { focusManager } from "@tanstack/react-query"
import { http, HttpResponse } from "msw"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

import type { BriefSummaryOut } from "@/api/generated"
import { listHandler } from "@/mocks/handlers"
import {
  REASONS,
  briefItem,
  briefList,
  failedChecksCard,
  readyCard,
  runningCard,
  scriptReadyCard,
  writingScriptCard,
} from "@/mocks/fixtures"
import { advance, SLACK_MS, useFakeTimers } from "@/test/fakeTime"
import { renderWithQuery } from "@/test/renderBoard"
import { server } from "@/test/server"

import { Board } from "./Board"
import { BOARD_LIMIT, BOARD_POLL_MS } from "./boardQuery"
import { BoardPage } from "./BoardPage"

const FULL = `limit=${BOARD_LIMIT}`
const RUNNING = `active=true&limit=${BOARD_LIMIT}`

/** Serves `items` (filtered by `?status=` as the API does) and records each GET's query string. */
function serveList(items: () => BriefSummaryOut[]) {
  const gets: string[] = []
  server.events.on("request:start", ({ request }) => {
    if (request.method === "GET")
      gets.push(new URL(request.url).search.slice(1))
  })
  server.use(listHandler(() => briefList(items())))
  return gets
}

const finishedCards = [
  briefItem({ id: "b_2", topic: "Honey bees", card: readyCard(14) }),
  briefItem({
    id: "b_1",
    topic: "El nino",
    card: failedChecksCard(REASONS.RETIRED, 9),
  }),
]

function refocus() {
  act(() => {
    focusManager.setFocused(false)
    focusManager.setFocused(true)
  })
}

afterEach(() => {
  server.events.removeAllListeners()
  focusManager.setFocused(undefined)
})

describe("polling only what runs", { timeout: 30_000 }, () => {
  beforeEach(() => {
    useFakeTimers()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it("fetches the full list once and then nothing while no card runs", async () => {
    const gets = serveList(() => finishedCards)
    renderWithQuery(<Board />)
    await advance(0)
    expect(screen.getByText("Honey bees")).toBeTruthy()

    await advance(4 * BOARD_POLL_MS)
    expect(gets).toEqual([FULL])
  })

  it("asks only for running topics, once per 3 s, while a card runs", async () => {
    let step = 2
    const gets = serveList(() => [
      briefItem({ id: "b_3", topic: "Tides", card: runningCard(step) }),
      ...finishedCards,
    ])
    renderWithQuery(<Board />)
    await advance(0)
    expect(screen.getByText("Step 2 of 10: Searching sources")).toBeTruthy()
    expect(gets).toEqual([FULL])

    step = 3
    await advance(BOARD_POLL_MS - 1)
    expect(gets).toEqual([FULL])
    await advance(SLACK_MS)
    expect(gets).toEqual([FULL, RUNNING])
    expect(screen.getByText("Step 3 of 10: Extracting claims")).toBeTruthy()
    // The finished cards stay as the full list left them.
    expect(screen.getByText("Honey bees")).toBeTruthy()
    expect(screen.getByText("El nino")).toBeTruthy()

    await advance(2 * BOARD_POLL_MS)
    expect(gets).toEqual([FULL, RUNNING, RUNNING, RUNNING])
  })

  it("fetches the full list once when a running card finishes, moves it, and stops polling", async () => {
    let done = false
    const gets = serveList(() => [
      briefItem({
        id: "b_3",
        topic: "Tides",
        card: done ? readyCard(12) : runningCard(4),
      }),
      ...finishedCards,
    ])
    renderWithQuery(<Board />)
    await advance(0)
    const researching = screen.getByRole("region", { name: "Researching" })
    const briefReady = screen.getByRole("region", { name: "Brief ready" })
    expect(within(researching).getByText("Tides")).toBeTruthy()

    done = true
    await advance(BOARD_POLL_MS + SLACK_MS)
    expect(gets).toEqual([FULL, RUNNING, FULL])
    expect(within(briefReady).getByText("Tides")).toBeTruthy()
    expect(within(researching).queryByText("Tides")).toBeNull()

    await advance(3 * BOARD_POLL_MS)
    expect(gets).toEqual([FULL, RUNNING, FULL])
  })

  it("keeps polling the others when one of two running cards finishes", async () => {
    let tidesDone = false
    const gets = serveList(() => [
      briefItem({ id: "b_4", topic: "Octopus brains", card: runningCard(2) }),
      briefItem({
        id: "b_3",
        topic: "Tides",
        card: tidesDone ? readyCard(12) : runningCard(5),
      }),
    ])
    renderWithQuery(<Board />)
    await advance(0)

    tidesDone = true
    await advance(BOARD_POLL_MS + SLACK_MS)
    expect(gets).toEqual([FULL, RUNNING, FULL])
    expect(
      within(screen.getByRole("region", { name: "Brief ready" })).getByText(
        "Tides"
      )
    ).toBeTruthy()

    await advance(BOARD_POLL_MS)
    expect(gets).toEqual([FULL, RUNNING, FULL, RUNNING])
  })

  it("keeps polling while a script is being written, and moves the card to Script ready when it's done", async () => {
    let written = false
    const gets = serveList(() => [
      briefItem({
        id: "b_3",
        topic: "Tides",
        card: written ? scriptReadyCard(12) : writingScriptCard(12),
      }),
      ...finishedCards,
    ])
    renderWithQuery(<Board />)
    await advance(0)
    const briefReady = screen.getByRole("region", { name: "Brief ready" })
    const scriptReady = screen.getByRole("region", { name: "Script ready" })
    expect(within(briefReady).getByText("Writing script…")).toBeTruthy()

    await advance(BOARD_POLL_MS + SLACK_MS)
    expect(gets).toEqual([FULL, RUNNING])

    written = true
    await advance(BOARD_POLL_MS + SLACK_MS)
    expect(gets).toEqual([FULL, RUNNING, RUNNING, FULL])
    expect(within(scriptReady).getByText("Tides")).toBeTruthy()
    expect(within(briefReady).queryByText("Tides")).toBeNull()

    await advance(3 * BOARD_POLL_MS)
    expect(gets).toEqual([FULL, RUNNING, RUNNING, FULL])
  })

  it("keeps checking every 3 s while Simone can't be reached on open, and stops once it can", async () => {
    let down = true
    const gets: string[] = []
    server.events.on("request:start", ({ request }) => {
      if (request.method === "GET")
        gets.push(new URL(request.url).search.slice(1))
    })
    server.use(
      http.get("*/briefs", () =>
        down
          ? HttpResponse.error()
          : HttpResponse.json(briefList(finishedCards))
      )
    )
    renderWithQuery(<Board />)
    await advance(SLACK_MS)
    expect(screen.getByText(/Couldn't reach Simone/)).toBeTruthy()

    down = false
    await advance(BOARD_POLL_MS + SLACK_MS)
    expect(screen.getByText("Honey bees")).toBeTruthy()

    const settled = gets.length
    await advance(4 * BOARD_POLL_MS)
    expect(gets).toHaveLength(settled)
  })

  it("keeps checking every 3 s after a failed refresh with nothing running, and clears the bar once Simone is back", async () => {
    let down = false
    server.use(
      http.get("*/briefs", () =>
        down
          ? HttpResponse.error()
          : HttpResponse.json(briefList(finishedCards))
      )
    )
    renderWithQuery(<Board />)
    await advance(SLACK_MS)
    expect(screen.getByText("Honey bees")).toBeTruthy()

    down = true
    refocus()
    await advance(SLACK_MS)
    expect(screen.getByText(/Connection lost/)).toBeTruthy()

    down = false
    await advance(BOARD_POLL_MS + SLACK_MS)
    expect(screen.queryByText(/Connection lost/)).toBeNull()
  })

  it("fetches the full list again when the window regains focus", async () => {
    const gets = serveList(() => finishedCards)
    renderWithQuery(<Board />)
    await advance(0)
    expect(gets).toEqual([FULL])

    refocus()
    await advance(SLACK_MS)
    expect(gets).toEqual([FULL, FULL])
  })
})

describe("Add topic and the running poll", () => {
  it(
    "refreshes the full list once after a 202, which shows the card and starts the running poll",
    async () => {
      const items: BriefSummaryOut[] = [...finishedCards]
      const gets = serveList(() => items)
      server.use(
        http.post("*/briefs", () => {
          items.unshift(
            briefItem({
              id: "b_9",
              topic: "Volcano lightning",
              card: runningCard(null),
            })
          )
          return HttpResponse.json(
            { id: "b_9", status: "running" },
            { status: 202 }
          )
        })
      )
      const user = userEvent.setup()
      renderWithQuery(<BoardPage />)
      await screen.findByText("Honey bees")
      expect(gets).toEqual([FULL])

      // Researching is empty here, so its own Add topic button shows too; use the header's.
      const [headerButton] = screen.getAllByRole("button", {
        name: "Add topic",
      })
      if (headerButton === undefined) throw new Error("no Add topic button")
      await user.click(headerButton)
      const box = await screen.findByRole("dialog", { name: "Add a topic" })
      await user.type(
        within(box).getByRole("textbox", { name: "Topic" }),
        "Volcano lightning{Enter}"
      )
      await waitFor(() =>
        expect(screen.queryByRole("dialog", { name: "Add a topic" })).toBeNull()
      )
      expect(screen.getByText("Volcano lightning")).toBeTruthy()
      expect(gets).toEqual([FULL, FULL])

      await waitFor(() => expect(gets).toEqual([FULL, FULL, RUNNING]), {
        timeout: BOARD_POLL_MS + 2000,
      })
    },
    BOARD_POLL_MS + 6000
  )
})
