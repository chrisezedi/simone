// Node's types, for `setImmediate` (see `advance`).
/// <reference types="node" />
import { act, screen } from "@testing-library/react"
import { delay, http, HttpResponse } from "msw"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

import { REQUEST_TIMEOUT_MS } from "@/api/timeout"
import { briefItem, briefList, runningCard } from "@/mocks/fixtures"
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

/**
 * Moves the fake clock on 1 ms at a time, yielding to the event loop after each step. MSW answers
 * through real I/O, which the fake clock doesn't drive, so a request (and the retry or render it
 * leads to) only settles between steps; `setImmediate` isn't faked, so it reaches that I/O. A
 * zero-delay timer set inside another timer runs 1 ms later on the fake clock, which is why "at
 * once" is checked a few ms after the moment (`SLACK_MS`).
 */
async function advance(ms: number) {
  await act(async () => {
    for (let step = 0; step <= ms; step++) {
      if (step > 0) await vi.advanceTimersByTimeAsync(1)
      for (let round = 0; round < 3; round++) {
        await new Promise((resolve) => setImmediate(resolve))
        await vi.advanceTimersByTimeAsync(0)
      }
    }
  })
}

const SLACK_MS = 5

function serveSwitchable() {
  const api: { state: Api } = { state: "up" }
  server.use(
    http.get("*/briefs", async () => {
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
    // Only the timers: MSW and React schedule their own work through other queues.
    vi.useFakeTimers({
      toFake: [
        "setTimeout",
        "clearTimeout",
        "setInterval",
        "clearInterval",
        "Date",
      ],
    })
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

    // That poll and its immediate retry both fail at once (within a few ms).
    await advance(SLACK_MS)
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
