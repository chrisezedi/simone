// Node's types, for `setImmediate` (see `advance`).
/// <reference types="node" />
import { act } from "@testing-library/react"
import { vi } from "vitest"

/**
 * Fakes only the timers: MSW and React schedule their own work through other queues. Call in a
 * `beforeEach`, with `vi.useRealTimers()` in the `afterEach`.
 */
export function useFakeTimers() {
  vi.useFakeTimers({
    toFake: [
      "setTimeout",
      "clearTimeout",
      "setInterval",
      "clearInterval",
      "Date",
    ],
  })
}

/**
 * Moves the fake clock on 1 ms at a time, yielding to the event loop after each step. MSW answers
 * through real I/O, which the fake clock doesn't drive, so a request (and the retry or render it
 * leads to) only settles between steps; `setImmediate` isn't faked, so it reaches that I/O. A
 * zero-delay timer set inside another timer runs 1 ms later on the fake clock, which is why "at
 * once" is checked a few ms after the moment (`SLACK_MS`).
 */
export async function advance(ms: number) {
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

export const SLACK_MS = 5
