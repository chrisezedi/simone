import { QueryClient } from "@tanstack/react-query"

/**
 * The one QueryClient setup, for the app and the tests.
 *
 * `networkMode: "always"`: the API is local (127.0.0.1), so the browser's own online flag says
 * nothing about whether Simone can be reached. With TanStack's default ("online"), a laptop with
 * wifi off would pause polling silently (no Connection lost bar) and hold an Add topic request
 * until the network came back, starting a paid run the user may have given up on.
 */
export function makeQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: { networkMode: "always" },
      mutations: { networkMode: "always" },
    },
  })
}
