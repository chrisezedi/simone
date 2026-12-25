import { useCallback } from "react"

import { isWebAddress } from "@/api/connectedAccounts"

import { sendTabToLogin, type LoginTripEnding } from "./googleLoginTrip"
import type { PublishNotice } from "./PublishFlowContext"

/** Said on the video's panel when a login answer came late, and the tab stayed here. */
export const LOGIN_NEEDED_BUT_OWNER_MOVED_ON =
  "Nothing was posted. Simone needs you to log in to Google again: press Publish, then Post."

export type OpenLoginForPost = (
  briefId: string,
  loginAddress: string | null,
  /** Called only when the tab is about to leave. */
  beforeLeaving: () => void
) => Promise<LoginTripEnding | "owner_moved_on" | "not_a_web_address">

/**
 * Opens the Google login address that Post was answered with.
 *
 * The tab leaves only if that video's review is still what the owner has open
 * (`mayLeaveForGoogle`): the answer can take a while, and something half typed must not be lost.
 * Otherwise the video's panel says that a login is needed.
 */
export function useOpenLoginForPost(
  sendTabTo: (address: string) => void,
  mayLeaveForGoogle: (briefId: string) => boolean,
  showNotice: (notice: PublishNotice) => void
): OpenLoginForPost {
  return useCallback(
    async (briefId, loginAddress, beforeLeaving) => {
      if (loginAddress === null || !isWebAddress(loginAddress))
        return "not_a_web_address"
      if (!mayLeaveForGoogle(briefId)) {
        showNotice({
          briefId,
          text: LOGIN_NEEDED_BUT_OWNER_MOVED_ON,
          isProblem: false,
          placement: "top_of_panel",
        })
        return "owner_moved_on"
      }
      beforeLeaving()
      return sendTabToLogin(sendTabTo, loginAddress)
    },
    [mayLeaveForGoogle, sendTabTo, showNotice]
  )
}
