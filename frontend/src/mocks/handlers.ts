import { http, HttpResponse, type JsonBodyType } from "msw"

import type { BriefListOut } from "@/api/generated"

// Handlers match `*/briefs`, so they answer whatever API address the client is pointed at.

/** `GET /briefs` answering with a list typed by the generated types. */
export function listHandler(list: BriefListOut | (() => BriefListOut)) {
  return http.get("*/briefs", () =>
    HttpResponse.json(typeof list === "function" ? list() : list)
  )
}

/**
 * `GET /briefs` answering with raw JSON, deliberately outside the generated types (ADR 0017):
 * the only way to serve a state or column the board doesn't know, which strict TypeScript can't
 * build from the closed unions without a cast.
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
