import { cleanup } from "@testing-library/react"
import { afterAll, afterEach, beforeAll } from "vitest"

import { configureApi } from "@/api/config"

import { TEST_API_URL } from "./apiUrl"
import { server } from "./server"

// jsdom has no window size to match, so tests see the narrow layout.
window.matchMedia = (query) =>
  Object.assign(new EventTarget(), {
    matches: false,
    media: query,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
  })

beforeAll(() => {
  configureApi(TEST_API_URL)
  server.listen({ onUnhandledFrame: "error" })
})

afterEach(async () => {
  cleanup()
  // Unmounting a review panel saves a change still waiting for its pause; let that request finish
  // under this test's handlers rather than reaching the next test's.
  await new Promise((resolve) => setTimeout(resolve, 10))
  server.resetHandlers()
})

afterAll(() => {
  server.close()
})
