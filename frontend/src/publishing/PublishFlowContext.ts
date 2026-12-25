import { createContext } from "react"

import type { OwnerTicks } from "./accountTicks"
import type { OpenLoginForPost } from "./useOpenLoginForPost"

/**
 * Where a notice is shown on the video's panel. The Publish button sits below the video player,
 * so a notice the owner didn't ask for by pressing Publish (a return from Google, or a login
 * answer that came late) goes above everything, where it is seen without scrolling.
 */
export type NoticePlacement = "top_of_panel" | "next_to_publish_button"

/** What a video's review needs to know after the tab came back from Google's login. */
export type ReturnFromLogin = {
  briefId: string
  /** The ticks the review had before the tab left. */
  ticks: OwnerTicks
  /** The owner allowed it, so YouTube is connected. */
  loggedIn: boolean
}

/** A sentence shown on one video's panel. */
export type PublishNotice = {
  briefId: string
  text: string
  isProblem: boolean
  placement: NoticePlacement
}

export type PublishFlow = {
  /** The video whose Publish is waiting for Simone's answer. */
  checkingBriefId: string | null
  notice: PublishNotice | null
  /** Presses Publish for a video. */
  publish: (briefId: string) => Promise<void>
  /** Opens the login address Post was answered with, if the owner is still at that review. */
  openLoginForPost: OpenLoginForPost
  /** Set after a return from Google, until that video's review has taken it. */
  returnFromLogin: ReturnFromLogin | null
  forgetReturnFromLogin: () => void
}

export const PublishFlowContext = createContext<PublishFlow | null>(null)
