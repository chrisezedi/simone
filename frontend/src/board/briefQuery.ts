import { queryOptions } from "@tanstack/react-query"

import { getOneBriefsBriefIdGet } from "@/api/generated"
import { getOneBriefsBriefIdGetQueryKey } from "@/api/generated/@tanstack/react-query.gen"
import { withTimeout } from "@/api/timeout"

import { BOARD_POLL_MS } from "./boardQuery"

/** The query key of one brief, `GET /briefs/{id}`. */
export function briefQueryKey(id: string) {
  return getOneBriefsBriefIdGetQueryKey({ path: { brief_id: id } })
}

/**
 * One brief, `GET /briefs/{id}`, for the panel.
 *
 * - **While its card is active** (a script being written), it is fetched again every 3 s, so
 *   the panel follows along.
 * - **Otherwise** it is fetched once and kept (`staleTime: Infinity`: no refetch on focus or on
 *   opening the panel again). When the card's state changes, the panel asks for it again
 *   (`BriefDetail`), so a newly written script still shows.
 *
 * A failed request is not retried on its own; the panel offers Retry instead.
 */
export function briefQueryOptions(id: string, cardIsActive: boolean) {
  return queryOptions({
    queryKey: briefQueryKey(id),
    queryFn: async ({ signal }) => {
      const { data } = await getOneBriefsBriefIdGet({
        path: { brief_id: id },
        signal: withTimeout(signal),
        throwOnError: true,
      })
      return data
    },
    staleTime: cardIsActive ? 0 : Infinity,
    refetchInterval: cardIsActive ? BOARD_POLL_MS : false,
    retry: false,
  })
}
