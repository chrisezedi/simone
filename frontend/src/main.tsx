import { QueryClientProvider } from "@tanstack/react-query"
import { StrictMode } from "react"
import { createRoot } from "react-dom/client"

import "./index.css"
import { apiBaseUrl, configureApi } from "@/api/config"
import { makeQueryClient } from "@/api/queryClient"

import App from "./App.tsx"

async function start(): Promise<void> {
  configureApi(apiBaseUrl())

  // Mock mode only (`pnpm dev:mock`): the fake API starts in the browser before the first
  // request. The dynamic import keeps the mocks out of every other build.
  if (import.meta.env.MODE === "mock") {
    const { startMockApi } = await import("./mocks/browser")
    await startMockApi()
  }

  const root = document.getElementById("root")
  if (root === null) throw new Error("index.html has no #root element")

  const queryClient = makeQueryClient()
  createRoot(root).render(
    <StrictMode>
      <QueryClientProvider client={queryClient}>
        <App />
      </QueryClientProvider>
    </StrictMode>
  )
}

void start()
