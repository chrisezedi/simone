import { queryOptions } from "@tanstack/react-query"

import { isErrorOut } from "./addTopic"
import {
  getConnectedAccountsConnectedAccountsGet,
  postYoutubeDisconnectConnectedAccountsYoutubeDisconnectPost,
  postYoutubeLoginConnectedAccountsYoutubeLoginPost,
  postYoutubeSwitchConnectedAccountsYoutubeSwitchPost,
} from "./generated"
import { getConnectedAccountsConnectedAccountsGetQueryKey } from "./generated/@tanstack/react-query.gen"
import { REQUEST_TIMEOUT_MS, withTimeout } from "./timeout"

/** What the page says when the API didn't answer with a refusal it explains. */
export const ACCOUNT_UNREACHABLE = "Couldn't reach Simone, try again"

/** The statuses whose `{ error }` body is the API's own reason for refusing. */
const REFUSAL_STATUSES: ReadonlySet<number> = new Set([400, 409])

/** The API refused a Connected accounts action and said why. */
export class AccountRefusedError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.name = "AccountRefusedError"
    this.status = status
  }
}

/** The API's answer was not what the page needs, so the action counts as failed. */
function failed(
  what: string,
  result: { response?: Response; error?: unknown }
): Error {
  const status = result.response?.status
  if (
    status !== undefined &&
    REFUSAL_STATUSES.has(status) &&
    isErrorOut(result.error)
  ) {
    return new AccountRefusedError(status, result.error.error)
  }
  return new Error(`${what} failed (status ${status ?? "none"})`, {
    cause: result.error,
  })
}

export const connectedAccountsQueryKey =
  getConnectedAccountsConnectedAccountsGetQueryKey()

/** How often the open page asks again, so a login that runs out shows without a reload. */
const ASK_AGAIN_EVERY_MS = 60_000

/**
 * `GET /connected-accounts`. The page asks again every time it opens, when the window regains
 * focus, and once a minute while the page is visible. One retry, straight away.
 */
export function connectedAccountsQueryOptions() {
  return queryOptions({
    queryKey: connectedAccountsQueryKey,
    queryFn: async ({ signal }) => {
      const { data } = await getConnectedAccountsConnectedAccountsGet({
        signal: withTimeout(signal),
        throwOnError: true,
      })
      return data
    },
    refetchOnMount: "always",
    refetchOnWindowFocus: "always",
    // Not in a hidden tab: the focus check on return covers that.
    refetchInterval: ASK_AGAIN_EVERY_MS,
    refetchIntervalInBackground: false,
    retry: 1,
    retryDelay: 0,
  })
}

/**
 * `POST /connected-accounts/youtube/login`: the Google login address for this board address.
 * Rejects with an `AccountRefusedError` for a 400 or 409 the API explains.
 */
export async function postLoginAddress(
  boardAddress: string,
  timeoutMs: number = REQUEST_TIMEOUT_MS
): Promise<string> {
  const result = await postYoutubeLoginConnectedAccountsYoutubeLoginPost({
    body: { board_address: boardAddress },
    signal: withTimeout(new AbortController().signal, timeoutMs),
  })
  if (result.data !== undefined) return result.data.login_url
  throw failed("POST /connected-accounts/youtube/login", result)
}

/** `POST /connected-accounts/youtube/switch`: resolves on 204, an empty reply. */
export async function postSwitchChannel(
  timeoutMs: number = REQUEST_TIMEOUT_MS
): Promise<void> {
  const result = await postYoutubeSwitchConnectedAccountsYoutubeSwitchPost({
    signal: withTimeout(new AbortController().signal, timeoutMs),
  })
  if (result.response?.status === 204) return
  throw failed("POST /connected-accounts/youtube/switch", result)
}

/** `POST /connected-accounts/youtube/disconnect`: resolves on 204, an empty reply. */
export async function postDisconnect(
  timeoutMs: number = REQUEST_TIMEOUT_MS
): Promise<void> {
  const result =
    await postYoutubeDisconnectConnectedAccountsYoutubeDisconnectPost({
      signal: withTimeout(new AbortController().signal, timeoutMs),
    })
  if (result.response?.status === 204) return
  throw failed("POST /connected-accounts/youtube/disconnect", result)
}

/** The line shown under a row's buttons for a failed action. */
export function accountActionFailureMessage(error: unknown): string {
  return error instanceof AccountRefusedError
    ? error.message
    : ACCOUNT_UNREACHABLE
}

/**
 * Only an address that starts with http:// or https:// is followed, so a reply that was
 * tampered with can't send the tab to `javascript:` or `data:`.
 */
export function isWebAddress(address: string): boolean {
  if (!/^https?:\/\/./i.test(address)) return false
  return URL.canParse(address)
}
