import { http, HttpResponse, type JsonBodyType } from "msw"

import type {
  BriefListOut,
  BriefOut,
  ConnectedAccountsOut,
} from "@/api/generated"
import { hasWorkInProgress } from "@/board/cardDisplay"

// Handlers match `*/briefs`, so they answer whatever API address the client is pointed at.

/**
 * The list as the API would answer it: only the items in `?status=…`, and with `?active=true`
 * only those with research running, a script being written, or a video waiting or being made.
 */
export function filterByStatus(list: BriefListOut, url: string): BriefListOut {
  const params = new URL(url).searchParams
  const status = params.get("status")
  const activeOnly = params.get("active") === "true"
  if (status === null && !activeOnly) return list
  return {
    items: list.items.filter(
      (item) =>
        (status === null || item.status === status) &&
        (!activeOnly || hasWorkInProgress(item.card))
    ),
    next_cursor: null,
  }
}

/** `GET /briefs` answering with a list typed by the generated types (honouring its filters). */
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

/**
 * `GET /briefs/{id}` answering from `find` (by id), or with the API's 404 when it returns
 * `undefined`. `requests` counts every call, so a test can check the brief is asked for once.
 */
export function briefHandler(find: (id: string) => BriefOut | undefined) {
  const requests: string[] = []
  const handler = http.get("*/briefs/:id", ({ params }) => {
    const id = typeof params.id === "string" ? params.id : ""
    requests.push(id)
    const brief = find(id)
    return brief === undefined
      ? HttpResponse.json({ error: "not found" }, { status: 404 })
      : HttpResponse.json(brief)
  })
  return { handler, requests }
}

/**
 * `GET /connected-accounts`, answering with the body (or what the function returns each time).
 * `requests` counts the calls, so a test can check the page asks again after an action or a focus.
 */
export function accountsHandler(
  body: ConnectedAccountsOut | (() => ConnectedAccountsOut)
) {
  const requests: number[] = []
  const handler = http.get("*/connected-accounts", () => {
    requests.push(requests.length + 1)
    return HttpResponse.json(typeof body === "function" ? body() : body)
  })
  return { handler, requests }
}

/** `GET /connected-accounts` failing as if the API were down. */
export function accountsDownHandler() {
  return http.get("*/connected-accounts", () => HttpResponse.error())
}
