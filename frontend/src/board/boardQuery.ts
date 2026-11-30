import { queryOptions, useQuery } from "@tanstack/react-query"

import {
  listAllBriefsGet,
  type ListAllBriefsGetData,
  type Options,
} from "@/api/generated"
import { listAllBriefsGetQueryKey } from "@/api/generated/@tanstack/react-query.gen"
import { withTimeout } from "@/api/timeout"

/** The board shows the newest 100 `api` topics (the API's `origin` defaults to `api`). */
export const BOARD_LIMIT = 100
export const BOARD_POLL_MS = 3000

const listOptions: Options<ListAllBriefsGetData> = {
  query: { limit: BOARD_LIMIT },
}

/** The board query's key; Add topic invalidates it after a 202 (spec, Data flow 6). */
export const boardQueryKey = listAllBriefsGetQueryKey(listOptions)

/**
 * The one "board" query (ADR 0016): polls every 3 s, paused in hidden tabs (the library default,
 * `refetchIntervalInBackground` left unset), one retry, and every request times out after 5 s.
 * When a refetch fails TanStack Query keeps the last good `data`; `isRefetchError` and
 * `dataUpdatedAt` are what the connection-lost bar reads.
 */
export function boardQueryOptions() {
  return queryOptions({
    queryKey: boardQueryKey,
    queryFn: async ({ signal }) => {
      const { data } = await listAllBriefsGet({
        ...listOptions,
        signal: withTimeout(signal),
        throwOnError: true,
      })
      return data
    },
    refetchInterval: BOARD_POLL_MS,
    retry: 1,
  })
}

export function useBoardQuery() {
  return useQuery(boardQueryOptions())
}
