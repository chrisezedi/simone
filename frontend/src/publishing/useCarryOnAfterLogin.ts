import { useEffect, useRef, useState } from "react"

import { isProblemResult, loginSentenceFor } from "@/accounts/loginResult"
import {
  readVideoLoginReturn,
  removeVideoLoginReturnFromAddress,
  type VideoLoginReturn,
} from "@/navigation"

import type { PublishFlowControls } from "./useCreatePublishFlow"

/**
 * Coming back from Google at `/?video=<brief id>&login=<result>`: opens that video, then
 *
 * - on `connected`, carries on as if Publish were pressed again (the review panel opens by
 *   itself), without a second trip to Google if the login is refused straight after;
 * - on any other result, says that result's sentence at the top of the video's panel and makes nothing.
 *
 * The address is read once (a pure read, so React StrictMode's second run sees the same) and
 * cleaned straight after, so a reload doesn't repeat it. Carrying on happens once: the guard is
 * a ref, which StrictMode keeps between its two runs.
 */
export function useCarryOnAfterLogin(
  publishing: PublishFlowControls,
  openVideo: (briefId: string) => void
): void {
  const [loginReturn] = useState<VideoLoginReturn | null>(() =>
    readVideoLoginReturn(window.location.search)
  )
  const carriedOn = useRef(false)
  const { publishAfterLogin, showNotice } = publishing

  useEffect(() => {
    removeVideoLoginReturnFromAddress()
    if (loginReturn === null || carriedOn.current) return
    carriedOn.current = true
    openVideo(loginReturn.briefId)
    if (loginReturn.result === "connected") {
      void publishAfterLogin(loginReturn.briefId)
      return
    }
    const text = loginSentenceFor(loginReturn.result)
    if (text !== null)
      showNotice({
        briefId: loginReturn.briefId,
        text,
        isProblem: isProblemResult(loginReturn.result),
        placement: "top_of_panel",
      })
  }, [loginReturn, openVideo, publishAfterLogin, showNotice])
}
