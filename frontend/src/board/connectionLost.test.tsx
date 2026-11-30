import { screen } from "@testing-library/react"
import { delay, http, HttpResponse } from "msw"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

import { REQUEST_TIMEOUT_MS } from "@/api/timeout"
import { briefItem, briefList, runningCard } from "@/mocks/fixtures"
import { advance, SLACK_MS, useFakeTimers } from "@/test/fakeTime"
import { renderWithQuery } from "@/test/renderBoard"
import { server } from "@/test/server"

import { Board } from "./Board"
import { BOARD_POLL_MS, canAddTopic, useBoardSnapshot } from "./boardQuery"

/** Reads the board's health the way the real Add topic button does. */
function AddTopicStandIn() {
  const board = useBoardSnapshot()
  return (
    <button type="button" disabled={!canAddTopic(board)}>
      Add topic
    </button>
  )
}

type Api = "up" | "refused" | "hung"

const BAR = /Connection lost, showing results from/

/** A board with one running card; `urls` lists every request made, in order. */
function serveSwitchable() {
  const api: { state: Api; urls: URL[] } = { state: "up", urls: [] }
  server.use(
    http.get("*/briefs", async ({ request }) => {
      api.urls.push(new URL(request.url))
      if (api.state === "refused") return HttpResponse.error()
      if (api.state === "hung") await delay("infinite")
      return HttpResponse.json(
        briefList([
          briefItem({ id: "b_1", topic: "Tides", card: runningCard(2) }),
        ])
      )
    })
  )
  return api
}

// Stepping the fake clock 1 ms at a time is CPU work: a busy machine needs more than the default
// 5 s of real time for the 13 fake seconds of the hung case.
describe("the connection-lost bar", { timeout: 30_000 }, () => {
  beforeEach(() => {
    useFakeTimers()
    vi.setSystemTime(new Date(2026, 10, 30, 14, 32, 10))
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it("appears as soon as a poll and its retry are refused, keeps the cards, and clears on the next good poll", async () => {
    const api = serveSwitchable()
    renderWithQuery(<Board />)
    await advance(0)
    expect(screen.getByText("Tides")).toBeTruthy()

    api.state = "refused"
    // The next poll is up to one interval away; nothing shows before it.
    await advance(BOARD_POLL_MS - 1)
    expect(screen.queryByText(BAR)).toBeNull()

    // That poll and its immediate retry both fail at once (within a few ms). They are the running
    // poll's: the full list is only asked for on open, focus and Add topic.
    const before = api.urls.length
    await advance(SLACK_MS)
    expect(
      api.urls.slice(before).map((url) => url.searchParams.get("status"))
    ).toEqual(["running", "running"])
    const bar = screen.getByRole("status")
    expect(bar.textContent).toMatch(
      "Connection lost, showing results from 14:32. Retrying…"
    )
    expect(screen.getByText("Tides")).toBeTruthy()

    // Further failed polls keep it (and keep the time of the last good data).
    await advance(BOARD_POLL_MS * 2)
    expect(screen.getByText(BAR)).toBeTruthy()

    api.state = "up"
    await advance(BOARD_POLL_MS)
    expect(screen.queryByText(BAR)).toBeNull()
    expect(screen.getByText("Tides")).toBeTruthy()
  })

  it("appears 10 seconds after a poll hits a hung API (5 s timeout, one immediate retry, 5 s timeout), then clears", async () => {
    const api = serveSwitchable()
    renderWithQuery(<Board />)
    await advance(0)
    expect(screen.getByText("Tides")).toBeTruthy()

    api.state = "hung"
    await advance(BOARD_POLL_MS) // the poll that hangs starts now
    expect(screen.queryByText(BAR)).toBeNull()

    await advance(2 * REQUEST_TIMEOUT_MS - 1)
    expect(screen.queryByText(BAR)).toBeNull()

    await advance(SLACK_MS)
    expect(screen.getByText(BAR)).toBeTruthy()
    expect(screen.getByText("Tides")).toBeTruthy()

    api.state = "up"
    await advance(BOARD_POLL_MS)
    expect(screen.queryByText(BAR)).toBeNull()
  })

  it("disables Add topic while it shows", async () => {
    const api = serveSwitchable()
    renderWithQuery(<Board headerActions={<AddTopicStandIn />} />)
    await advance(0)
    const button = () => screen.getByRole("button", { name: "Add topic" })
    expect(button()).toHaveProperty("disabled", false)

    api.state = "refused"
    await advance(BOARD_POLL_MS + SLACK_MS)
    expect(screen.getByText(BAR)).toBeTruthy()
    expect(button()).toHaveProperty("disabled", true)

    api.state = "up"
    await advance(BOARD_POLL_MS)
    expect(button()).toHaveProperty("disabled", false)
  })
})
