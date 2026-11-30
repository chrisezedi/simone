import { queryOptions } from "@tanstack/react-query"

import { getOneBriefsBriefIdGet } from "@/api/generated"
import { getOneBriefsBriefIdGetQueryKey } from "@/api/generated/@tanstack/react-query.gen"
import { withTimeout } from "@/api/timeout"

/**
 * One finished brief, `GET /briefs/{id}`. A ready brief no longer changes, so it is fetched once
 * and kept (`staleTime: Infinity`: no refetch on focus or on opening the panel again). A failed
 * request is not retried on its own; the panel offers Retry instead.
 */
export function briefQueryOptions(id: string) {
  const options = { path: { brief_id: id } }
  return queryOptions({
    queryKey: getOneBriefsBriefIdGetQueryKey(options),
    queryFn: async ({ signal }) => {
      const { data } = await getOneBriefsBriefIdGet({
        ...options,
        signal: withTimeout(signal),
        throwOnError: true,
      })
      return data
    },
    staleTime: Infinity,
    retry: false,
  })
}
