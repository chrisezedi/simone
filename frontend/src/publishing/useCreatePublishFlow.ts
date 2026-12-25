import { useQueryClient } from "@tanstack/react-query"
import { useCallback, useRef, useState } from "react"

import { refreshBoard } from "@/board/boardQuery"

import type { NoticePlacement, PublishNotice } from "./PublishFlowContext"
import { makePostForReview } from "./makePostForReview"

export type PublishFlowControls = {
  /** The video whose Publish is waiting for Simone's answer. */
  checkingBriefId: string | null
  notice: PublishNotice | null
  /** The Publish button. */
  publish: (briefId: string) => Promise<void>
  /** Opens the review again after a login; a refusal is said at the top of the panel. */
  reopenReviewAfterLogin: (briefId: string) => Promise<void>
  showNotice: (notice: PublishNotice | null) => void
}

/**
 * The Publish button's work, kept at the board so a return from Google can open the review without
 * a button press. One at a time. When Simone says the post is ready the review panel opens
 * (`openReview`) and the board is refreshed, so the card shows the draft being written.
 */
export function useCreatePublishFlow(
  openReview: (briefId: string) => void
): PublishFlowControls {
  const queryClient = useQueryClient()
  const [checkingBriefId, setCheckingBriefId] = useState<string | null>(null)
  const [notice, showNotice] = useState<PublishNotice | null>(null)
  // Set synchronously, so a second press in the same moment can't start a second check.
  const checkInProgress = useRef(false)

  const makePostAndOpenReview = useCallback(
    async (briefId: string, placement: NoticePlacement) => {
      if (checkInProgress.current) return
      checkInProgress.current = true
      setCheckingBriefId(briefId)
      showNotice(null)
      const result = await makePostForReview(briefId)
      if (result.kind === "failed")
        showNotice({
          briefId,
          text: result.sentence,
          isProblem: true,
          placement,
        })
      else {
        void refreshBoard(queryClient)
        openReview(briefId)
      }
      checkInProgress.current = false
      setCheckingBriefId(null)
    },
    [openReview, queryClient]
  )

  const publish = useCallback(
    (id: string) => makePostAndOpenReview(id, "next_to_publish_button"),
    [makePostAndOpenReview]
  )
  const reopenReviewAfterLogin = useCallback(
    (id: string) => makePostAndOpenReview(id, "top_of_panel"),
    [makePostAndOpenReview]
  )

  return {
    checkingBriefId,
    notice,
    publish,
    reopenReviewAfterLogin,
    showNotice,
  }
}
