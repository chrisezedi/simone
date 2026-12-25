/** How long to wait for Google's page before saying it didn't open. */
export const LOGIN_PAGE_NEVER_OPENED_AFTER_MS = 8000

/**
 * What happened to a trip to Google's login that didn't take the owner away for good:
 *
 * - `came_back`: the browser's Back button showed this page again from its memory;
 * - `never_opened`: the trip was stopped before the page left.
 */
export type LoginTripEnding = "came_back" | "never_opened"

/**
 * Sends the tab to Google's login. Normally the page is gone and nothing here ever answers, so a
 * caller that waits keeps its button off while the tab is on its way.
 */
export function sendTabToLogin(
  sendTabTo: (address: string) => void,
  address: string
): Promise<LoginTripEnding> {
  return new Promise((resolve) => {
    function endTrip(ending: LoginTripEnding) {
      clearTimeout(stoppedTripTimer)
      window.removeEventListener("pageshow", noticeReturnFromBrowserMemory)
      resolve(ending)
    }
    function noticeReturnFromBrowserMemory(event: PageTransitionEvent) {
      if (event.persisted) endTrip("came_back")
    }
    const stoppedTripTimer = setTimeout(
      () => endTrip("never_opened"),
      LOGIN_PAGE_NEVER_OPENED_AFTER_MS
    )
    window.addEventListener("pageshow", noticeReturnFromBrowserMemory)
    sendTabTo(address)
  })
}
