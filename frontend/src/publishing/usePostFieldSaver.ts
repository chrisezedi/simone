import { useQueryClient } from "@tanstack/react-query"
import { useCallback, useEffect, useRef, useState } from "react"

import type { EditPostRequest, PostOut } from "@/api/generated"
import {
  PostRefusedError,
  savePostEdits,
  postFailureSentence,
  postQueryKey,
} from "@/api/postDraft"

import { descriptionProblem, titleProblem } from "./postFieldRules"

/** The fields the owner can change. */
export type EditableField = "title" | "description" | "privacy"
type Fields = Pick<PostOut, EditableField>
/** What the owner has changed and Simone hasn't confirmed saving yet. */
type Edits = Partial<Fields>

const EDITABLE_FIELDS: readonly EditableField[] = [
  "title",
  "description",
  "privacy",
]

/** How long after the last keystroke the text is saved by itself. */
export const SAVE_AFTER_TYPING_MS = 1000

export type SaveStatus =
  | { kind: "idle" }
  | { kind: "saving" }
  | { kind: "saved" }
  | { kind: "failed"; sentence: string }

export type PostFieldSaver = {
  /** What each field shows: the owner's unsaved change, or else what Simone has. */
  shown: Fields
  /** The reason the unsaved text in a field can't be sent, or null. */
  problems: { title: string | null; description: string | null }
  status: SaveStatus
  change: <Field extends EditableField>(
    field: Field,
    value: Fields[Field]
  ) => void
  /**
   * Saves what the owner changed, now. Resolves true when nothing unsaved is left, and false when
   * something couldn't be saved (the status says why).
   */
  flush: () => Promise<boolean>
  /** Why the owner's unsaved changes aren't saved: limits they break, or a failed save. */
  unsavedReasons: string[]
  /**
   * Leaving a field saves straight away, except after a failed save: that is only tried again
   * when the owner types or presses Try saving again.
   */
  saveAfterLeavingField: () => void
  /** The fields whose change Simone doesn't hold yet. */
  unsavedFields: () => EditableField[]
  /** Whether the owner has changes Simone doesn't hold yet. */
  hasUnsavedChanges: () => boolean
  /** The same, as a value that changes with the screen (the tab's "leave site?" warning). */
  hasUnsavedWork: boolean
  /**
   * For Write again: saves what can be saved, then, only if the owner's privacy choice is saved,
   * holds back every further save until `releaseHeldSaves`, so nothing is sent between the
   * request and its answer. Resolves whether the privacy choice is saved.
   */
  saveThenHoldFurtherSaves: () => Promise<boolean>
  releaseHeldSaves: () => void
  /** Forgets every unsaved change (the owner chose to leave without saving). */
  discardChanges: () => void
  /**
   * Forgets the unsaved title and description (a new draft replaces them). An unsaved privacy
   * choice is kept: a new draft doesn't touch it.
   */
  discardTextChanges: () => void
}

/** What of the edits differs from the post Simone holds. */
function differingFrom(edits: Edits, post: PostOut): Edits {
  const differing: Edits = {}
  for (const field of EDITABLE_FIELDS) {
    const edited = edits[field]
    if (edited !== undefined && edited !== post[field]) {
      Object.assign(differing, { [field]: edited })
    }
  }
  return differing
}

/** What is still unsaved once `sent` has been saved: a field is dropped only if it still holds what was sent. */
function editsWithoutSavedFields(edits: Edits, sent: EditPostRequest): Edits {
  const stillUnsaved: Edits = { ...edits }
  for (const field of EDITABLE_FIELDS) {
    if (sent[field] !== undefined && stillUnsaved[field] === sent[field])
      delete stillUnsaved[field]
  }
  return stillUnsaved
}

/**
 * Whether the post held now is newer than a save's answer: a new draft began after the save was
 * sent, and the answer doesn't know about it.
 */
function holdsNewerPostThan(
  held: PostOut | undefined,
  answer: PostOut
): boolean {
  return held?.draft_status === "writing" && answer.draft_status !== "writing"
}

/** The changes Simone would accept: a field that breaks a limit is left out, not sent. */
function sendableChanges(edits: Edits, post: PostOut): EditPostRequest {
  const changes: EditPostRequest = {}
  const differing = differingFrom(edits, post)
  if (differing.title !== undefined && titleProblem(differing.title) === null) {
    changes.title = differing.title
  }
  if (
    differing.description !== undefined &&
    descriptionProblem(differing.description, post.credits_line) === null
  ) {
    changes.description = differing.description
  }
  if (differing.privacy !== undefined) changes.privacy = differing.privacy
  return changes
}

/**
 * Saving the owner's changes to one video's post.
 *
 * - **One save at a time, the last wins:** a save sends the fields changed so far; anything changed
 *   meanwhile goes in the next, after the first has answered.
 * - **A refresh never overwrites a field being changed:** each field shows the owner's unsaved
 *   text if there is any, else Simone's. A saved change is dropped only if the field still holds
 *   what was sent.
 * - **A failed save keeps the text**, and says so; it is never called saved.
 * - The answer goes into the cache of the video it was sent for (the id is captured), so an answer
 *   that arrives after the owner moved to another video can't show up there.
 */
export function usePostFieldSaver(
  briefId: string,
  post: PostOut
): PostFieldSaver {
  const queryClient = useQueryClient()
  const [edits, setEdits] = useState<Edits>({})
  const [status, setStatus] = useState<SaveStatus>({ kind: "idle" })
  // The same edits, readable inside the save loop without waiting for a render.
  const editsNow = useRef<Edits>({})
  const saveRunning = useRef<Promise<boolean> | null>(null)
  // While Write again's request is out, no new save may start.
  const savesHeld = useRef(false)
  const pauseTimer = useRef<ReturnType<typeof setTimeout> | null>(null)

  const stopWaitingForPause = useCallback(() => {
    if (pauseTimer.current === null) return
    clearTimeout(pauseTimer.current)
    pauseTimer.current = null
  }, [])

  const keepEdits = useCallback((next: Edits) => {
    editsNow.current = next
    setEdits(next)
  }, [])

  const heldPost = useCallback(
    () => queryClient.getQueryData<PostOut>(postQueryKey(briefId)),
    [queryClient, briefId]
  )

  /** One save request, then its answer into the cache and out of the edits. False when it failed. */
  const saveOnce = useCallback(
    async (id: string, changes: EditPostRequest): Promise<boolean> => {
      const key = postQueryKey(id)
      setStatus({ kind: "saving" })
      try {
        const saved = await savePostEdits(id, changes)
        // A read that started before the save would bring back the old text.
        await queryClient.cancelQueries({ queryKey: key })
        if (holdsNewerPostThan(queryClient.getQueryData<PostOut>(key), saved))
          void queryClient.invalidateQueries({ queryKey: key })
        else queryClient.setQueryData(key, saved)
        keepEdits(editsWithoutSavedFields(editsNow.current, changes))
        return true
      } catch (error) {
        setStatus({ kind: "failed", sentence: postFailureSentence(error) })
        // A refusal may mean the post changed under us (a draft began, or it left draft).
        if (error instanceof PostRefusedError)
          void queryClient.invalidateQueries({ queryKey: key })
        return false
      }
    },
    [keepEdits, queryClient]
  )

  const saveUntilNothingIsLeft = useCallback(async (): Promise<boolean> => {
    if (savesHeld.current) return false
    const id = briefId
    let savedSomething = false
    for (;;) {
      const held = queryClient.getQueryData<PostOut>(postQueryKey(id))
      if (held === undefined) return false
      keepEdits(differingFrom(editsNow.current, held))
      const changes = sendableChanges(editsNow.current, held)
      if (Object.keys(changes).length === 0) break
      if (!(await saveOnce(id, changes))) return false
      savedSomething = true
    }
    const nothingLeft = Object.keys(editsNow.current).length === 0
    setStatus(
      savedSomething && nothingLeft ? { kind: "saved" } : { kind: "idle" }
    )
    return nothingLeft
  }, [briefId, keepEdits, queryClient, saveOnce])

  // A save already running will pick up what changed meanwhile, so it is the answer to a new call.
  const flush = useCallback((): Promise<boolean> => {
    stopWaitingForPause()
    if (saveRunning.current !== null) return saveRunning.current
    const running = saveUntilNothingIsLeft().finally(() => {
      saveRunning.current = null
    })
    saveRunning.current = running
    return running
  }, [saveUntilNothingIsLeft, stopWaitingForPause])

  const change = useCallback(
    <Field extends EditableField>(field: Field, value: Fields[Field]) => {
      const next: Edits = { ...editsNow.current }
      next[field] = value
      keepEdits(next)
      setStatus((current) =>
        current.kind === "saved" ? { kind: "idle" } : current
      )
      // Text is saved a moment after the last keystroke; a choice (privacy) is saved by its own
      // caller at once.
      if (field !== "privacy") {
        stopWaitingForPause()
        pauseTimer.current = setTimeout(() => {
          pauseTimer.current = null
          void flush()
        }, SAVE_AFTER_TYPING_MS)
      }
    },
    [keepEdits, flush, stopWaitingForPause]
  )

  // The panel going away saves what is waiting for its pause, rather than dropping it.
  useEffect(
    () => () => {
      if (pauseTimer.current === null) return
      void flush()
    },
    [flush]
  )

  const unsavedFields = useCallback((): EditableField[] => {
    const held = heldPost()
    const unsaved =
      held === undefined
        ? editsNow.current
        : differingFrom(editsNow.current, held)
    return EDITABLE_FIELDS.filter((field) => unsaved[field] !== undefined)
  }, [heldPost])

  const saveThenHoldFurtherSaves = useCallback(async (): Promise<boolean> => {
    await flush()
    const privacyChoiceIsSaved = editsNow.current.privacy === undefined
    if (privacyChoiceIsSaved) savesHeld.current = true
    return privacyChoiceIsSaved
  }, [flush])

  const releaseHeldSaves = useCallback(() => {
    savesHeld.current = false
  }, [])

  const discardChanges = useCallback(() => {
    stopWaitingForPause()
    keepEdits({})
    setStatus({ kind: "idle" })
  }, [keepEdits, stopWaitingForPause])

  const discardTextChanges = useCallback(() => {
    stopWaitingForPause()
    const { privacy } = editsNow.current
    keepEdits(privacy === undefined ? {} : { privacy })
    setStatus({ kind: "idle" })
  }, [keepEdits, stopWaitingForPause])

  const shown: Fields = {
    title: edits.title ?? post.title,
    description: edits.description ?? post.description,
    privacy: edits.privacy ?? post.privacy,
  }
  const problems = {
    // The title Simone sent counts too: an empty one is said to be empty even if never edited.
    title: titleProblem(shown.title),
    description:
      edits.description === undefined
        ? null
        : descriptionProblem(edits.description, post.credits_line),
  }
  const unsavedReasons = [
    problems.title,
    problems.description,
    status.kind === "failed" ? `Not saved: ${status.sentence}` : null,
  ].filter((reason) => reason !== null)
  return {
    shown,
    problems,
    unsavedReasons,
    saveAfterLeavingField: () => {
      if (status.kind !== "failed") void flush()
    },
    status,
    change,
    flush,
    unsavedFields,
    hasUnsavedChanges: () => unsavedFields().length > 0,
    hasUnsavedWork: Object.keys(differingFrom(edits, post)).length > 0,
    saveThenHoldFurtherSaves,
    releaseHeldSaves,
    discardChanges,
    discardTextChanges,
  }
}
