import { useQueryClient } from "@tanstack/react-query"
import { useRef, useState } from "react"

import type { PostOut } from "@/api/generated"
import {
  PostRefusedError,
  fetchPost,
  postFailureSentence,
  postQueryKey,
  requestAnotherDraft,
} from "@/api/postDraft"
import { briefQueryKey } from "@/board/briefQuery"
import { refreshBoard } from "@/board/boardQuery"

import { postShowsANewDraft } from "./newDraftEvidence"
import type { PostFieldSaver } from "./usePostFieldSaver"

/** The server's refusal when the owner's edits would be replaced without their say-so. */
const NEEDS_CONSENT_STATUS = 409

/** Said when the owner's privacy choice couldn't be saved first: nothing was sent. */
export const PRIVACY_CHOICE_NOT_SAVED =
  "Your choice of who can see the video isn't saved, so Simone didn't write again. Your choice is still here."

/** Said when no answer came and the post can't show whether a new draft was started. */
export const NEW_DRAFT_UNCLEAR =
  "Simone didn't answer, and this panel can't tell whether a new draft was started. Check the cost on the video's panel before pressing Write again: a new draft adds about a cent."

export type WriteAgain = {
  /** Asking the owner first: writing again would replace their changes. */
  asking: boolean
  sending: boolean
  failure: string | null
  /** The Write again button. */
  start: () => Promise<void>
  /** "Replace my changes" in the question. */
  confirm: () => Promise<void>
  /** "Keep my text" in the question. */
  decline: () => void
}

/**
 * Write again: another draft from Simone.
 *
 * - The owner's changes are saved first, and their privacy choice must be saved before anything is
 *   sent (if it can't be, nothing is sent and the choice stays).
 * - If the owner has changed the text, they are asked before it is replaced (inside the panel, not
 *   a browser box).
 * - From the moment the changes are saved until Simone answers, no other save starts.
 * - Once Simone has taken the request, only the unsaved title and description are forgotten, so
 *   the new draft shows when it arrives; the board and the post are read again so "Writing…"
 *   shows at once.
 * - When no answer comes, the post is read before saying anything failed (the draft may have been
 *   started anyway, and pressing again would pay twice).
 */
export function useWriteAgain(
  briefId: string,
  saver: PostFieldSaver
): WriteAgain {
  const queryClient = useQueryClient()
  const [asking, setAsking] = useState(false)
  const [sending, setSending] = useState(false)
  const [failure, setFailure] = useState<string | null>(null)
  // Set synchronously, so a double click can't ask (and pay) twice.
  const lock = useRef(false)

  async function readEverythingAgain() {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: postQueryKey(briefId) }),
      queryClient.invalidateQueries({ queryKey: briefQueryKey(briefId) }),
      refreshBoard(queryClient),
    ])
  }

  async function showNewDraftIsBeingWritten() {
    saver.discardTextChanges()
    setAsking(false)
    await readEverythingAgain()
  }

  /** The post is read after no answer: a new draft was started, or no one can say. */
  async function settleAfterNoAnswer(before: PostOut | undefined) {
    let after: PostOut | null = null
    try {
      after = await fetchPost(briefId)
    } catch {
      // The post can't be read either: the same as a post that looks unchanged.
    }
    if (
      before !== undefined &&
      after !== null &&
      postShowsANewDraft(before, after)
    )
      await showNewDraftIsBeingWritten()
    else setFailure(NEW_DRAFT_UNCLEAR)
  }

  /** The server refused. A missing say-so may mean the post was edited in another tab. */
  async function settleAfterRefusal(
    error: PostRefusedError,
    replaceMyEdits: boolean
  ) {
    await queryClient.invalidateQueries({ queryKey: postQueryKey(briefId) })
    const held = queryClient.getQueryData<PostOut>(postQueryKey(briefId))
    if (
      error.status === NEEDS_CONSENT_STATUS &&
      !replaceMyEdits &&
      held?.edited_by_owner === true
    ) {
      setAsking(true)
      return
    }
    setFailure(postFailureSentence(error))
  }

  /** Sends the request. The saver's saves are already held; they are released when this ends. */
  async function sendWithSavesHeld(replaceMyEdits: boolean) {
    setSending(true)
    setFailure(null)
    const before = queryClient.getQueryData<PostOut>(postQueryKey(briefId))
    try {
      await requestAnotherDraft(briefId, replaceMyEdits)
      await showNewDraftIsBeingWritten()
    } catch (error) {
      if (error instanceof PostRefusedError)
        await settleAfterRefusal(error, replaceMyEdits)
      else await settleAfterNoAnswer(before)
    } finally {
      saver.releaseHeldSaves()
      setSending(false)
    }
  }

  /** Saves the owner's changes and holds further saves; false (and a sentence) when the privacy choice isn't saved. */
  async function holdSavesOnceTheChoiceIsSaved(): Promise<boolean> {
    const choiceIsSaved = await saver.saveThenHoldFurtherSaves()
    if (!choiceIsSaved) setFailure(PRIVACY_CHOICE_NOT_SAVED)
    return choiceIsSaved
  }

  async function runUnlessBusy(work: () => Promise<void>) {
    if (lock.current) return
    lock.current = true
    try {
      await work()
    } finally {
      lock.current = false
    }
  }

  return {
    asking,
    sending,
    failure,
    start: () =>
      runUnlessBusy(async () => {
        setFailure(null)
        if (!(await holdSavesOnceTheChoiceIsSaved())) return
        const held = queryClient.getQueryData<PostOut>(postQueryKey(briefId))
        const wouldReplaceEdits =
          held?.edited_by_owner === true || saver.hasUnsavedChanges()
        if (wouldReplaceEdits) {
          saver.releaseHeldSaves()
          setAsking(true)
        } else await sendWithSavesHeld(false)
      }),
    confirm: () =>
      runUnlessBusy(async () => {
        setFailure(null)
        if (!(await holdSavesOnceTheChoiceIsSaved())) return
        await sendWithSavesHeld(true)
      }),
    decline: () => setAsking(false),
  }
}
