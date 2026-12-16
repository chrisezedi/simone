import { createContext } from "react"

/**
 * Where a notice is shown on the video's panel. The Publish button sits below the video player,
 * so a notice the owner didn't ask for by pressing Publish (a return from Google, or a login
 * answer that came late) goes above everything, where it is seen without scrolling.
 */
export type NoticePlacement = "top_of_panel" | "next_to_publish_button"

/** A sentence shown on one video's panel. */
export type PublishNotice = {
  briefId: string
  text: string
  isProblem: boolean
  placement: NoticePlacement
}

export type PublishFlow = {
  /** The video whose Publish is being checked (or whose tab is on its way to Google). */
  checkingBriefId: string | null
  notice: PublishNotice | null
  /** Presses Publish for a video. */
  publish: (briefId: string) => Promise<void>
}

export const PublishFlowContext = createContext<PublishFlow | null>(null)
