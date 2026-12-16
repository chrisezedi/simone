import { setupWorker } from "msw/browser"

import { mockHandlers } from "./mockApi"

/** Starts the fake API in the browser (mock mode only; see main.tsx). */
export async function startMockApi(): Promise<void> {
  const params = new URLSearchParams(window.location.search)
  const mode = params.get("mock")
  const worker = setupWorker(
    ...mockHandlers({
      mode,
      account: params.get("mockaccount"),
      loadedAt: Date.now(),
      now: () => Date.now(),
      postDelayMs: 800,
    })
  )
  // Anything that isn't the API (Vite's own files) goes through untouched.
  await worker.start({ onUnhandledFrame: "bypass" })
}
