/** Sends this tab to another address (Google's login page). Tests and the page replace it. */
export function sendThisTabTo(address: string): void {
  window.location.assign(address)
}
