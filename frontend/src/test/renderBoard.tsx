import { QueryClientProvider } from "@tanstack/react-query"
import { render } from "@testing-library/react"
import type { ReactElement } from "react"

import { makeQueryClient } from "@/api/queryClient"

/** Renders a component with a fresh query cache, so no test sees another test's data. */
export function renderWithQuery(ui: ReactElement) {
  const queryClient = makeQueryClient()
  return {
    queryClient,
    ...render(
      <QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>
    ),
  }
}
