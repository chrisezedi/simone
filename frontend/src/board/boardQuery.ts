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
 *
 * When the bar appears: once a poll and its one retry have both failed. The retry runs straight
 * away (`retryDelay: 0`), so a refused connection shows the bar at the poll that hit it (at most
 * 3 s after the API stops), and a hung API shows it 10 s after that poll started (two 5 s
 * timeouts), at most 13 s after the API stops.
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
    retryDelay: 0,
  })
}

/** The polling observer. Only the Board mounts it. */
export function useBoardQuery() {
  return useQuery(boardQueryOptions())
}

/**
 * The same cached list for everything outside the Board (Add topic, the summary panel). It never
 * fetches or polls on its own, so the list is still asked for once every 3 s.
 */
export function useBoardSnapshot() {
  return useQuery({ ...boardQueryOptions(), enabled: false })
}

type BoardHealth = { data: unknown; isError: boolean; isRefetchError: boolean }

/** The API stopped answering after the board had loaded: show the bar over the last good cards. */
export function isConnectionLost(board: BoardHealth): boolean {
  return board.isRefetchError
}

/** Add topic needs a board that loaded and whose last request worked. */
export function canAddTopic(board: BoardHealth): boolean {
  return board.data !== undefined && !board.isError
}
