import { http, HttpResponse } from "msw"

import type { PostAccountOut, YouTubeAccountOut } from "@/api/generated"

import {
  ACCOUNT_API_ERRORS,
  connectedAccountsBody,
  connectedYouTube,
  keysMissingYouTube,
  loginRanOutYouTube,
  notConnectedYouTube,
  otherChannelWaitingYouTube,
  reconnectSoonYouTube,
} from "./fixtures"

/** The state the YouTube row starts in, from `?mockaccount=` in the address (mock mode only). */
function startingYouTube(word: string | null, now: number): YouTubeAccountOut {
  switch (word) {
    case "connected":
      return connectedYouTube()
    case "soon":
      return reconnectSoonYouTube(new Date(now + 20 * 3_600_000).toISOString())
    case "ran_out":
      return loginRanOutYouTube()
    case "keys_missing":
      return keysMissingYouTube()
    case "other_channel":
      return otherChannelWaitingYouTube()
    default:
      return notConnectedYouTube()
  }
}

/**
 * Mock mode's Connected accounts routes. Connect "logs in" at once: the login address is the
 * board's own, with `login=connected` and `mockaccount=connected`, so the page that opens
 * afterwards shows Connected (a reload starts the mock over, so the state travels in the address).
 * Switch and Disconnect change the state until the next reload. Other login results can be seen by
 * opening `/?page=connected-accounts&login=<result>`.
 */
export function mockAccountsHandlers(
  startingWord: string | null,
  isDown: () => boolean,
  now: number = Date.now()
) {
  return createMockAccounts(startingWord, isDown, now).handlers
}

/** The same routes, with a way to ask whether YouTube can be posted to now (the review needs it). */
export function createMockAccounts(
  startingWord: string | null,
  isDown: () => boolean,
  now: number = Date.now()
) {
  let youtube = startingYouTube(startingWord, now)

  const handlers = [
    http.get("*/connected-accounts", () =>
      isDown()
        ? HttpResponse.error()
        : HttpResponse.json(connectedAccountsBody(youtube))
    ),
    http.post("*/connected-accounts/youtube/login", async ({ request }) => {
      if (isDown()) return HttpResponse.error()
      if (youtube.state === "keys_missing")
        return HttpResponse.json(
          { error: ACCOUNT_API_ERRORS.KEYS_MISSING },
          { status: 409 }
        )
      const body: unknown = await request.json()
      const boardAddress =
        typeof body === "object" &&
        body !== null &&
        "board_address" in body &&
        typeof body.board_address === "string"
          ? body.board_address
          : ""
      return HttpResponse.json({
        login_url: `${boardAddress}/?page=connected-accounts&mockaccount=connected&login=connected`,
      })
    }),
    http.post("*/connected-accounts/youtube/switch", () => {
      if (isDown()) return HttpResponse.error()
      const waiting = youtube.other_channel
      if (waiting === null)
        return HttpResponse.json(
          { error: ACCOUNT_API_ERRORS.NO_CHANNEL_WAITING },
          { status: 409 }
        )
      youtube = connectedYouTube({
        channel_title: waiting.title,
        channel_handle: waiting.handle,
      })
      return new HttpResponse(null, { status: 204 })
    }),
    http.post("*/connected-accounts/youtube/disconnect", () => {
      if (isDown()) return HttpResponse.error()
      youtube = notConnectedYouTube()
      return new HttpResponse(null, { status: 204 })
    }),
  ]

  return {
    handlers,
    youTubeConnection: (): PostAccountOut["connection_status"] =>
      youtube.state === "keys_missing" ? "not_connected" : youtube.state,
  }
}
