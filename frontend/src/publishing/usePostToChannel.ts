import { useQueryClient } from "@tanstack/react-query"
import { useContext, useRef, useState } from "react"

import type { PostOut } from "@/api/generated"
import {
  postFailureSentence,
  postQueryKey,
  requestPostToYouTube,
} from "@/api/postDraft"
import { refreshBoard } from "@/board/boardQuery"

import { PublishFlowContext } from "./PublishFlowContext"
import type { PostFieldSaver } from "./usePostFieldSaver"

export const CHANGES_NOT_SAVED_SO_NOT_POSTED =
  "Your changes couldn't be saved, so nothing was posted."

export type PostToChannel = {
  sending: boolean
  failure: string | null
  post: () => Promise<void>
}

/**
 * The final button: saves what is unsaved, then asks Simone to post exactly what is on screen. If
 * Google needs a new login, the tab goes there and comes back to this review.
 */
export function usePostToChannel(
  briefId: string,
  channelName: PostOut["channel_name"],
  saver: PostFieldSaver
): PostToChannel {
  const queryClient = useQueryClient()
  const publishFlow = useContext(PublishFlowContext)
  const [sending, setSending] = useState(false)
  const [failure, setFailure] = useState<string | null>(null)
  // Set synchronously, so a double click can't send twice.
  const lock = useRef(false)

  async function saveThenPost() {
    const approved = saver.shown
    if (!(await saver.flush())) {
      setFailure(CHANGES_NOT_SAVED_SO_NOT_POSTED)
      return
    }
    try {
      const answer = await requestPostToYouTube(briefId, {
        ...approved,
        channel_name: channelName ?? "",
        board_address: window.location.origin,
      })
      if (answer.outcome === "login_needed") await publishFlow?.publish(briefId)
    } catch (error) {
      setFailure(postFailureSentence(error))
    }
    // Read again even after a failure: with no answer, the upload may have started anyway.
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: postQueryKey(briefId) }),
      refreshBoard(queryClient),
    ])
  }

  return {
    sending,
    failure,
    post: async () => {
      if (lock.current) return
      lock.current = true
      setSending(true)
      setFailure(null)
      try {
        await saveThenPost()
      } finally {
        lock.current = false
        setSending(false)
      }
    },
  }
}
