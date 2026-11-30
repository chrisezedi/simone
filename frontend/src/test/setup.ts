import { cleanup } from "@testing-library/react"
import { afterAll, afterEach, beforeAll } from "vitest"

import { configureApi } from "@/api/config"

import { TEST_API_URL } from "./apiUrl"
import { server } from "./server"

beforeAll(() => {
  configureApi(TEST_API_URL)
  server.listen({ onUnhandledFrame: "error" })
})

afterEach(() => {
  cleanup()
  server.resetHandlers()
})

afterAll(() => {
  server.close()
})
