import { http, HttpResponse, type JsonBodyType } from "msw"

import type { BriefListOut } from "@/api/generated"

// Handlers match `*/briefs`, so they answer whatever API address the client is pointed at.

/** The list as the API would answer it: only the items in `?status=…` when that is asked for. */
export function filterByStatus(list: BriefListOut, url: string): BriefListOut {
  const status = new URL(url).searchParams.get("status")
  if (status === null) return list
  return {
    items: list.items.filter((item) => item.status === status),
    next_cursor: null,
  }
}

/** `GET /briefs` answering with a list typed by the generated types (honouring `?status=`). */
export function listHandler(list: BriefListOut | (() => BriefListOut)) {
  return http.get("*/briefs", ({ request }) =>
    HttpResponse.json(
      filterByStatus(typeof list === "function" ? list() : list, request.url)
    )
  )
}

/**
 * `GET /briefs` answering with raw JSON, deliberately outside the generated types (ADR 0017):
 * the only way to serve a state or column the board doesn't know, which strict TypeScript can't
 * build from the closed unions without a cast. It ignores `?status=`: the same body answers the
 * running poll, so give it no card that finishes.
 */
export function rawListHandler(body: JsonBodyType | (() => JsonBodyType)) {
  return http.get("*/briefs", () =>
    HttpResponse.json(typeof body === "function" ? body() : body)
  )
}

/** `GET /briefs` failing as if the API were down. */
export function listDownHandler() {
  return http.get("*/briefs", () => HttpResponse.error())
}
