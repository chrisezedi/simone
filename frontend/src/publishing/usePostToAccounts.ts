import { useQueryClient } from "@tanstack/react-query"
import { useRef, useState } from "react"

import type { PostOut } from "@/api/generated"
import {
  PostRefusedError,
  postFailureSentence,
  postQueryKey,
  requestSendPost,
} from "@/api/postDraft"
import { refreshBoard } from "@/board/boardQuery"

import type { TickableAccount } from "./accountTicks"
import { isEmptyTitle } from "./postFieldRules"
import { forgetKeptTicks, keepTicksDuringLogin } from "./ticksKeptDuringLogin"
import type { AccountTicks } from "./useAccountTicks"
import type { PostFieldSaver } from "./usePostFieldSaver"
import { usePublishFlowFromBoard } from "./usePublishFlowFromBoard"

export const CHANGES_NOT_SAVED_SO_NOT_POSTED =
  "Your changes couldn't be saved, so nothing was posted."

/** What the panel says when Simone gave a login address that isn't a web address. */
export const LOGIN_ADDRESS_REFUSED =
  "Simone gave an address that isn't a web address, so the login wasn't opened. Try again."

/** Said when the tab was sent to Google but the page never left. */
export const LOGIN_NEVER_OPENED =
  "Google's login didn't open. Press Post to try again."

export type PostToAccounts = {
  sending: boolean
  failure: string | null
  /** Post was pressed since this review opened. */
  wasPressed: boolean
  post: () => Promise<void>
}

/**
 * The Post button: saves what is unsaved, then asks Simone to post exactly what is on screen to
 * every ticked account. If YouTube needs a new login, nothing is posted anywhere: the tab goes to
 * the address Simone gave and comes back to this review with the same ticks.
 */
export function usePostToAccounts(
  briefId: string,
  ticks: AccountTicks,
  saver: PostFieldSaver
): PostToAccounts {
  const queryClient = useQueryClient()
  const { openLoginForPost } = usePublishFlowFromBoard()
  const [sending, setSending] = useState(false)
  const [failure, setFailure] = useState<string | null>(null)
  const [wasPressed, setWasPressed] = useState(false)
  // Set synchronously, so a double click can't send twice.
  const lock = useRef(false)

  async function readPostAndBoardAgain() {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: postQueryKey(briefId) }),
      refreshBoard(queryClient),
    ])
  }

  /**
   * Saves the changes; false when one that matters is still unsaved. An empty title can't be saved
   * by an edit, but only YouTube needs one: without YouTube, Post itself stores it.
   */
  async function saveWhatWillBePosted(
    title: string,
    accounts: TickableAccount[]
  ): Promise<boolean> {
    await saver.flush()
    const goesToYouTube = accounts.some(
      ({ platform }) => platform === "youtube"
    )
    const titleMayStayUnsaved = !goesToYouTube && isEmptyTitle(title)
    return saver
      .unsavedFields()
      .every((field) => field === "title" && titleMayStayUnsaved)
  }

  function everyAccountHasItOrWill(accounts: TickableAccount[]): boolean {
    const post = queryClient.getQueryData<PostOut>(postQueryKey(briefId))
    return accounts.every((sent) =>
      post?.accounts.some(
        ({ platform, delivery_status }) =>
          platform === sent.platform &&
          (delivery_status === "posting" || delivery_status === "posted")
      )
    )
  }

  /** A refusal sent nothing. With no answer the posting may have started, so the post is read. */
  async function settleAfterError(error: unknown, accounts: TickableAccount[]) {
    await readPostAndBoardAgain()
    if (!(error instanceof PostRefusedError)) {
      ticks.settleAfterSending()
      if (everyAccountHasItOrWill(accounts)) return
    }
    setFailure(postFailureSentence(error))
  }

  async function logInFirst(loginAddress: string | null) {
    const ending = await openLoginForPost(briefId, loginAddress, () =>
      keepTicksDuringLogin(briefId, ticks.toKeepDuringLogin())
    )
    forgetKeptTicks(briefId) // still at this review, which has its ticks
    if (ending === "not_a_web_address") setFailure(LOGIN_ADDRESS_REFUSED)
    if (ending === "never_opened") setFailure(LOGIN_NEVER_OPENED)
  }

  async function saveThenSend() {
    const textOnScreen = saver.shown
    const accounts = ticks.tickedAccounts
    if (!(await saveWhatWillBePosted(textOnScreen.title, accounts))) {
      setFailure(CHANGES_NOT_SAVED_SO_NOT_POSTED)
      return
    }
    try {
      const answer = await requestSendPost(briefId, {
        ...textOnScreen,
        accounts: accounts.map(({ platform, account_name }) => ({
          platform,
          account_name,
        })),
        board_address: window.location.origin,
      })
      if (answer.outcome === "login_needed") {
        await logInFirst(answer.login_url)
        return
      }
    } catch (error) {
      await settleAfterError(error, accounts)
      return
    }
    await readPostAndBoardAgain()
    ticks.settleAfterSending()
  }

  return {
    sending,
    failure,
    wasPressed,
    post: async () => {
      if (lock.current) return
      lock.current = true
      setSending(true)
      setWasPressed(true)
      setFailure(null)
      try {
        await saveThenSend()
      } finally {
        lock.current = false
        setSending(false)
      }
    },
  }
}
