import { useQueryClient } from "@tanstack/react-query"
import { useCallback, useEffect, useRef, useState } from "react"

import { refreshBoard } from "@/board/boardQuery"

import type { PublishFlow, PublishNotice } from "./PublishFlowContext"
import { publishVideo } from "./publishVideo"

/** How long the button stays off after the tab was sent to Google, if the page doesn't leave. */
export const GOOGLE_TRIP_STOPPED_WAIT_MS = 8000

/** Said on the panel when a login answer came late, and the tab was not sent to Google. */
export const LOGIN_NEEDED_BUT_OWNER_MOVED_ON =
  "Simone needs you to log in to Google again. Press Publish to do that."

/** Said when the tab was sent to Google but the page never left. */
export const GOOGLE_TRIP_STOPPED =
  "Google's login didn't open. Press Publish to try again."

export type PublishFlowControls = {
  flow: PublishFlow
  /** Presses Publish without a second trip to Google (for the return from the login). */
  publishAfterLogin: (briefId: string) => Promise<void>
  showNotice: (notice: PublishNotice | null) => void
}

/**
 * The Publish button's work, kept at the board so a return from Google can carry on without a
 * button press. One check at a time. When Simone says the post is ready the review panel opens
 * (`openReview`) and the board is refreshed, so the card shows the draft being written.
 *
 * When the login is needed the tab leaves for Google, but only if that video's panel is still the
 * one the owner has open and nothing else is open on top (`mayLeaveForGoogle`): Publish can take
 * 15 seconds, and a half-typed topic must not be lost. The button stays off while the tab is on its
 * way. The browser's Back button shows this page again from its memory and turns it on; if the
 * trip is stopped before the page leaves, it turns on by itself after a short wait.
 */
export function useCreatePublishFlow(
  sendTabTo: (address: string) => void,
  openReview: (briefId: string) => void,
  mayLeaveForGoogle: (briefId: string) => boolean
): PublishFlowControls {
  const queryClient = useQueryClient()
  const [checkingBriefId, setCheckingBriefId] = useState<string | null>(null)
  const [notice, showNotice] = useState<PublishNotice | null>(null)
  // Set synchronously, so a second press in the same moment can't start a second check.
  const checkInProgress = useRef(false)
  const stoppedTripTimer = useRef<ReturnType<typeof setTimeout> | null>(null)

  const stopWaitingForTrip = useCallback(() => {
    if (stoppedTripTimer.current === null) return
    clearTimeout(stoppedTripTimer.current)
    stoppedTripTimer.current = null
  }, [])

  const turnPublishBackOn = useCallback(() => {
    checkInProgress.current = false
    setCheckingBriefId(null)
  }, [])

  useEffect(() => {
    function showAgainFromBrowserMemory(event: PageTransitionEvent) {
      if (!event.persisted) return
      stopWaitingForTrip()
      turnPublishBackOn()
    }
    window.addEventListener("pageshow", showAgainFromBrowserMemory)
    return () => {
      window.removeEventListener("pageshow", showAgainFromBrowserMemory)
      stopWaitingForTrip()
    }
  }, [stopWaitingForTrip, turnPublishBackOn])

  const sendTabToGoogle = useCallback(
    (briefId: string, address: string) => {
      sendTabTo(address)
      stopWaitingForTrip()
      stoppedTripTimer.current = setTimeout(() => {
        stoppedTripTimer.current = null
        turnPublishBackOn()
        showNotice({
          briefId,
          text: GOOGLE_TRIP_STOPPED,
          isProblem: false,
          placement: "next_to_publish_button",
        })
      }, GOOGLE_TRIP_STOPPED_WAIT_MS)
    },
    [sendTabTo, stopWaitingForTrip, turnPublishBackOn]
  )

  const checkLoginAndOpenReview = useCallback(
    async (briefId: string, mayOpenGoogle: boolean) => {
      if (checkInProgress.current) return
      checkInProgress.current = true
      setCheckingBriefId(briefId)
      showNotice(null)
      const result = await publishVideo(
        briefId,
        window.location.origin,
        mayOpenGoogle
      )
      if (result.kind === "go_to_google" && mayLeaveForGoogle(briefId)) {
        sendTabToGoogle(briefId, result.address)
        return
      }
      if (result.kind === "go_to_google")
        showNotice({
          briefId,
          text: LOGIN_NEEDED_BUT_OWNER_MOVED_ON,
          isProblem: false,
          placement: "top_of_panel",
        })
      else if (result.kind === "failed")
        showNotice({
          briefId,
          text: result.sentence,
          isProblem: true,
          placement: mayOpenGoogle ? "next_to_publish_button" : "top_of_panel",
        })
      else {
        void refreshBoard(queryClient)
        openReview(briefId)
      }
      turnPublishBackOn()
    },
    [
      mayLeaveForGoogle,
      openReview,
      queryClient,
      sendTabToGoogle,
      turnPublishBackOn,
    ]
  )

  const publish = useCallback(
    (id: string) => checkLoginAndOpenReview(id, true),
    [checkLoginAndOpenReview]
  )
  const publishAfterLogin = useCallback(
    (id: string) => checkLoginAndOpenReview(id, false),
    [checkLoginAndOpenReview]
  )

  return {
    flow: { checkingBriefId, notice, publish },
    publishAfterLogin,
    showNotice,
  }
}
