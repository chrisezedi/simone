import { useCallback, useEffect, useState } from "react"

/** The board's two pages. No router package: the address says which one is open. */
export type Page = "board" | "connected-accounts"

const PAGE_KEY = "page"
const LOGIN_KEY = "login"
const VIDEO_KEY = "video"
const CONNECTED_ACCOUNTS = "connected-accounts"

/** The page named by an address's query string; anything unknown is the board. */
export function pageFromAddress(search: string): Page {
  return new URLSearchParams(search).get(PAGE_KEY) === CONNECTED_ACCOUNTS
    ? "connected-accounts"
    : "board"
}

/**
 * The address of a page. Only `page` (and, for the board, a leftover `login` and `video`) change; other
 * words such as `?mock=` stay.
 */
export function addressForPage(
  page: Page,
  pathname: string,
  search: string
): string {
  const params = new URLSearchParams(search)
  if (page === "board") {
    params.delete(PAGE_KEY)
    params.delete(LOGIN_KEY)
    params.delete(VIDEO_KEY)
  } else {
    params.set(PAGE_KEY, CONNECTED_ACCOUNTS)
  }
  const query = params.toString()
  return query === "" ? pathname : `${pathname}?${query}`
}

/** Takes `login` out of the address in place, so a reload doesn't show its sentence again. */
export function removeLoginFromAddress(): void {
  const params = new URLSearchParams(window.location.search)
  if (!params.has(LOGIN_KEY)) return
  params.delete(LOGIN_KEY)
  const query = params.toString()
  window.history.replaceState(
    window.history.state,
    "",
    `${window.location.pathname}${query === "" ? "" : `?${query}`}${window.location.hash}`
  )
}

/** Where Google's login sent the owner back to: a video on the board, and how the login ended. */
export type VideoLoginReturn = { briefId: string; result: string }

/** `?video=<brief id>&login=<result>`, as Publish's login return writes it; `null` otherwise. */
export function readVideoLoginReturn(search: string): VideoLoginReturn | null {
  const params = new URLSearchParams(search)
  const briefId = params.get(VIDEO_KEY)
  const result = params.get(LOGIN_KEY)
  return briefId === null || briefId === "" || result === null
    ? null
    : { briefId, result }
}

/** Takes `video` and `login` out of the address in place, so a reload doesn't repeat the return. */
export function removeVideoLoginReturnFromAddress(): void {
  const params = new URLSearchParams(window.location.search)
  if (!params.has(VIDEO_KEY) && !params.has(LOGIN_KEY)) return
  params.delete(VIDEO_KEY)
  params.delete(LOGIN_KEY)
  const query = params.toString()
  window.history.replaceState(
    window.history.state,
    "",
    `${window.location.pathname}${query === "" ? "" : `?${query}`}${window.location.hash}`
  )
}

/**
 * Which page is open. Opening one adds a history entry, so the browser's Back button returns
 * to the page before; a reload or a copied address opens the same page.
 */
export function usePage(): { page: Page; goTo: (page: Page) => void } {
  const [page, setPage] = useState<Page>(() =>
    pageFromAddress(window.location.search)
  )

  useEffect(() => {
    const followBrowserHistory = () =>
      setPage(pageFromAddress(window.location.search))
    window.addEventListener("popstate", followBrowserHistory)
    return () => window.removeEventListener("popstate", followBrowserHistory)
  }, [])

  const goTo = useCallback((next: Page) => {
    window.history.pushState(
      null,
      "",
      addressForPage(next, window.location.pathname, window.location.search)
    )
    setPage(next)
  }, [])

  return { page, goTo }
}
