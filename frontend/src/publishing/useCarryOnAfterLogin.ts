import { useCallback, useEffect, useRef, useState } from "react"

import { isProblemResult, loginSentenceFor } from "@/accounts/loginResult"
import {
  readVideoLoginReturn,
  removeVideoLoginReturnFromAddress,
  type VideoLoginReturn,
} from "@/navigation"

import type { ReturnFromLogin } from "./PublishFlowContext"
import { forgetKeptTicks, readKeptTicks } from "./ticksKeptDuringLogin"
import type { PublishFlowControls } from "./useCreatePublishFlow"

/**
 * Coming back from Google at `/?video=<brief id>&login=<result>`: opens that video, then
 *
 * - on `connected`, opens its review again. Nothing is posted until the owner presses Post;
 * - on any other result, says that result's sentence at the top of the video's panel and makes nothing.
 *
 * The ticks kept before the login are given to that video's next review, whatever the result.
 *
 * The address and the kept ticks are read once (a pure read, so React StrictMode's second run sees the same) and
 * cleaned straight after, so a reload doesn't repeat it. Carrying on happens once: the guard is
 * a ref, which StrictMode keeps between its two runs.
 */
export function useCarryOnAfterLogin(
  publishing: PublishFlowControls,
  openVideo: (briefId: string) => void
): {
  returnFromLogin: ReturnFromLogin | null
  forgetReturnFromLogin: () => void
} {
  const [loginReturn] = useState<VideoLoginReturn | null>(() =>
    readVideoLoginReturn(window.location.search)
  )
  const [returnFromLogin, setReturnFromLogin] =
    useState<ReturnFromLogin | null>(() =>
      loginReturn === null
        ? null
        : {
            briefId: loginReturn.briefId,
            ticks: readKeptTicks(loginReturn.briefId),
            loggedIn: loginReturn.result === "connected",
          }
    )
  const forgetReturnFromLogin = useCallback(() => setReturnFromLogin(null), [])
  const carriedOn = useRef(false)
  const { reopenReviewAfterLogin, showNotice } = publishing

  useEffect(() => {
    removeVideoLoginReturnFromAddress()
    if (loginReturn === null || carriedOn.current) return
    carriedOn.current = true
    forgetKeptTicks(loginReturn.briefId)
    openVideo(loginReturn.briefId)
    if (loginReturn.result === "connected") {
      void reopenReviewAfterLogin(loginReturn.briefId)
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
  }, [loginReturn, openVideo, reopenReviewAfterLogin, showNotice])

  return { returnFromLogin, forgetReturnFromLogin }
}
