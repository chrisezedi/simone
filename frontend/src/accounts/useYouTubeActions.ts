import { useQueryClient } from "@tanstack/react-query"
import { useEffect, useRef, useState, type RefObject } from "react"

import {
  AccountRefusedError,
  accountActionFailureMessage,
  connectedAccountsQueryKey,
  isWebAddress,
  postDisconnect,
  postLoginAddress,
  postSwitchChannel,
} from "@/api/connectedAccounts"

import { CONNECTED_SENTENCE_TEXT } from "./loginResult"
import type { LoginSentence } from "./useLoginSentence"

/** What the row says when Simone's reply was not an address a browser should be sent to. */
export const LOGIN_ADDRESS_REFUSED =
  "Simone gave an address that isn't a web address, so the login wasn't opened. Try again."

class LoginAddressRefusedError extends Error {}

function failureMessage(error: unknown): string {
  return error instanceof LoginAddressRefusedError
    ? LOGIN_ADDRESS_REFUSED
    : accountActionFailureMessage(error)
}

const DISCONNECTED_SENTENCE: LoginSentence = {
  text: "Disconnected",
  isProblem: false,
}
const SWITCHED_SENTENCE: LoginSentence = {
  text: CONNECTED_SENTENCE_TEXT,
  isProblem: false,
}

export type YouTubeActions = {
  /** The label of the button that is working, or null. Every button waits while one works. */
  workingButtonLabel: string | null
  /** What went wrong with the last action, or null. */
  failure: string | null
  /** Connect, Reconnect and Log in again all do this. */
  logIn: (label: string) => Promise<void>
  switchChannel: (label: string) => Promise<void>
  disconnect: (label: string) => Promise<void>
}

/**
 * The YouTube row's buttons: one action at a time, a refresh of the row after each, and what went
 * wrong shown in words. Pressing a button clears the page's sentence, so it never contradicts the
 * row; Disconnect and Switch then say what is now true. After a login starts, the tab is on its way
 * to Google, so the buttons stay off; they come back if the browser's Back button shows this page
 * again from its memory. When the pressed button goes away, focus moves to the row's heading.
 */
export function useYouTubeActions(
  sendTabTo: (address: string) => void,
  sayInStatusRegion: (sentence: LoginSentence | null) => void,
  headingToFocus: RefObject<HTMLHeadingElement | null>
): YouTubeActions {
  const queryClient = useQueryClient()
  const [workingButtonLabel, setWorkingButtonLabel] = useState<string | null>(
    null
  )
  const [failure, setFailure] = useState<string | null>(null)
  // Set synchronously, so a second click in the same moment can't start a second action.
  const actionInProgress = useRef(false)
  const lastPressedLabel = useRef<string | null>(null)
  const focusedWhenPressed = useRef<Element | null>(null)

  useEffect(() => {
    function showAgainFromBrowserMemory(event: PageTransitionEvent) {
      if (!event.persisted) return
      actionInProgress.current = false
      setWorkingButtonLabel(null)
    }
    window.addEventListener("pageshow", showAgainFromBrowserMemory)
    return () =>
      window.removeEventListener("pageshow", showAgainFromBrowserMemory)
  }, [])

  // After every render: if the pressed button's label is no longer on any button of the row, the
  // button went away (React may reuse the same element under a new label, so the label is the
  // test). The refreshed row can arrive a render after the action ends, so the label is
  // remembered until the button goes. Keyboard focus then moves to the heading, unless the owner
  // has put it somewhere else since pressing.
  useEffect(() => {
    const pressedLabel = lastPressedLabel.current
    const row = headingToFocus.current?.parentElement
    if (pressedLabel === null || !row) return
    if (workingButtonLabel !== null) return
    const labelsNow = Array.from(row.querySelectorAll("button"), (button) =>
      button.textContent?.trim()
    )
    if (labelsNow.includes(pressedLabel)) return
    lastPressedLabel.current = null
    const active = document.activeElement
    const ownerHasNotMovedFocus =
      active === null ||
      active === document.body ||
      active === focusedWhenPressed.current
    if (ownerHasNotMovedFocus) headingToFocus.current?.focus()
  })

  function refreshRow(): Promise<void> {
    return queryClient.invalidateQueries({
      queryKey: connectedAccountsQueryKey,
      exact: true,
    })
  }

  async function runOneActionAtATime(
    label: string,
    send: () => Promise<void>,
    sentenceWhenDone: LoginSentence | null,
    leavesThePage: boolean
  ) {
    if (actionInProgress.current) return
    actionInProgress.current = true
    lastPressedLabel.current = label
    focusedWhenPressed.current = document.activeElement
    setWorkingButtonLabel(label)
    setFailure(null)
    sayInStatusRegion(null)
    let stillLeavingThePage = leavesThePage
    try {
      await send()
      if (!leavesThePage) await refreshRow()
      sayInStatusRegion(sentenceWhenDone)
    } catch (error) {
      setFailure(failureMessage(error))
      // A refusal means the row may be out of date (another tab got there first).
      if (error instanceof AccountRefusedError) await refreshRow()
      stillLeavingThePage = false
    }
    if (stillLeavingThePage) return
    actionInProgress.current = false
    setWorkingButtonLabel(null)
  }

  async function sendToGoogle() {
    const address = await postLoginAddress(window.location.origin)
    if (!isWebAddress(address)) throw new LoginAddressRefusedError()
    sendTabTo(address)
  }

  return {
    workingButtonLabel,
    failure,
    logIn: (label) => runOneActionAtATime(label, sendToGoogle, null, true),
    switchChannel: (label) =>
      runOneActionAtATime(label, postSwitchChannel, SWITCHED_SENTENCE, false),
    disconnect: (label) =>
      runOneActionAtATime(label, postDisconnect, DISCONNECTED_SENTENCE, false),
  }
}
