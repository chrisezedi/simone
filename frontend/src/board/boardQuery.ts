import { queryOptions, useQuery, type QueryClient } from "@tanstack/react-query"

import {
  listAllBriefsGet,
  type BriefListOut,
  type ListAllBriefsGetData,
  type Options,
} from "@/api/generated"
import { listAllBriefsGetQueryKey } from "@/api/generated/@tanstack/react-query.gen"
import { withTimeout } from "@/api/timeout"

import { hasWorkInProgress } from "./cardDisplay"

/** The board shows the newest 100 `api` topics (the API's `origin` defaults to `api`). */
export const BOARD_LIMIT = 100
export const BOARD_POLL_MS = 3000

const listOptions: Options<ListAllBriefsGetData> = {
  query: { limit: BOARD_LIMIT },
}

const activeOptions: Options<ListAllBriefsGetData> = {
  query: { active: true, limit: BOARD_LIMIT },
}

/** The board's full list; Add topic refreshes it after a 202 (spec, Data flow 6). */
export const boardQueryKey = listAllBriefsGetQueryKey(listOptions)

/** The list of cards with work in progress, which the board polls while there are any. */
export const activeQueryKey = listAllBriefsGetQueryKey(activeOptions)

/**
 * Refreshes the full list, and only the full list: the active poll's key shares its prefix, so
 * without `exact` it would be refetched too.
 */
export function refreshBoard(queryClient: QueryClient): Promise<void> {
  return queryClient.invalidateQueries({ queryKey: boardQueryKey, exact: true })
}

/** The cards with work in progress: research, a script, a video, or a post's draft. */
function activeIds(list: BriefListOut | undefined): Set<string> {
  return new Set(
    (list?.items ?? [])
      .filter((item) => hasWorkInProgress(item.card))
      .map((item) => item.id)
  )
}

function onlyActive(list: BriefListOut): BriefListOut {
  const active = activeIds(list)
  return {
    items: list.items.filter((item) => active.has(item.id)),
    next_cursor: null,
  }
}

/**
 * The full list (ADR 0016, revised): fetched when the board opens, when the window regains focus
 * or the tab becomes visible again (the library's `refetchOnWindowFocus`), and after Add topic.
 * It polls on its own only while its last fetch failed (every 3 s, until Simone answers). One
 * retry, straight away, and every request times out after 5 s.
 * When a refetch fails TanStack Query keeps the last good `data`.
 *
 * Each good answer also fills the active poll's cache with the cards it shows in progress, so the
 * poll starts one interval later rather than asking straight away for what was just fetched.
 */
export function boardQueryOptions() {
  return queryOptions({
    queryKey: boardQueryKey,
    queryFn: async ({ signal, client }) => {
      const { data } = await listAllBriefsGet({
        ...listOptions,
        signal: withTimeout(signal),
        throwOnError: true,
      })
      client.setQueryData(activeQueryKey, onlyActive(data))
      return data
    },
    // Only while broken: when the last fetch failed (first load or a refresh), check again every
    // 3 s until Simone answers, so "keeps retrying" stays true; healthy and idle, no requests.
    refetchInterval: (query) =>
      query.state.status === "error" ? BOARD_POLL_MS : false,
    retry: 1,
    retryDelay: 0,
  })
}

/**
 * The active poll: while at least one card has work in progress (research running, or a script
 * being written), one `GET /briefs?active=true` every 3 s (paused in hidden tabs, the library
 * default). Its items are patched into the full list by id. A card that was active and is missing
 * from the answer has finished, so the full list is fetched once to move it with its reason.
 * When nothing is in progress, it is switched off (`enabled`).
 *
 * When the bar appears: once a poll and its one retry have both failed. The retry runs straight
 * away (`retryDelay: 0`), so a refused connection shows the bar at the poll that hit it (at most
 * 3 s after the API stops), and a hung API shows it 10 s after that poll started (two 5 s
 * timeouts), at most 13 s after the API stops.
 */
export function activeQueryOptions(enabled: boolean) {
  return queryOptions({
    queryKey: activeQueryKey,
    queryFn: async ({ signal, client }) => {
      const { data } = await listAllBriefsGet({
        ...activeOptions,
        signal: withTimeout(signal),
        throwOnError: true,
      })
      const latest = new Map(data.items.map((item) => [item.id, item]))
      const before = client.getQueryData<BriefListOut>(boardQueryKey)
      const finished = [...activeIds(before)].some((id) => !latest.has(id))
      // Patch first: a patch marks the list fresh, which would undo an earlier invalidate.
      client.setQueryData<BriefListOut>(boardQueryKey, (list) =>
        list === undefined
          ? undefined
          : {
              ...list,
              items: list.items.map((item) => latest.get(item.id) ?? item),
            }
      )
      if (finished) void refreshBoard(client)
      return data
    },
    enabled,
    refetchInterval: BOARD_POLL_MS,
    // The full list covers focus and reconnect; the poll only runs on its interval.
    staleTime: BOARD_POLL_MS,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    retry: 1,
    retryDelay: 0,
  })
}

export type BoardHealth = {
  data: BriefListOut | undefined
  dataUpdatedAt: number
  isError: boolean
  isRefetchError: boolean
}

function useBoard(polling: boolean): BoardHealth {
  const board = useQuery({ ...boardQueryOptions(), enabled: polling })
  const anyActive = activeIds(board.data).size > 0
  const active = useQuery(activeQueryOptions(polling && anyActive))
  // The poll's failure only counts while something is in progress: once nothing is, it is
  // switched off and its last error would otherwise never clear.
  const pollFailed = anyActive && active.isError
  return {
    data: board.data,
    dataUpdatedAt: board.dataUpdatedAt,
    isError: board.isError || pollFailed,
    isRefetchError: board.isRefetchError || pollFailed,
  }
}

/** The fetching and polling observers. Only the Board mounts them. */
export function useBoardQuery(): BoardHealth {
  return useBoard(true)
}

/**
 * The same cached list and health for everything outside the Board (Add topic, the summary
 * panel). It never fetches or polls on its own.
 */
export function useBoardSnapshot(): BoardHealth {
  return useBoard(false)
}

/** The API stopped answering after the board had loaded: show the bar over the last good cards. */
export function isConnectionLost(board: BoardHealth): boolean {
  return board.isRefetchError
}

/** Add topic needs a board that loaded and whose last request worked. */
export function canAddTopic(board: BoardHealth): boolean {
  return board.data !== undefined && !board.isError
}
