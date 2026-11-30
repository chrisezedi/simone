import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { render } from "@testing-library/react"
import type { ReactElement } from "react"

/** Renders a component with a fresh query cache, so no test sees another test's data. */
export function renderWithQuery(ui: ReactElement) {
  const queryClient = new QueryClient()
  return {
    queryClient,
    ...render(
      <QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>
    ),
  }
}
