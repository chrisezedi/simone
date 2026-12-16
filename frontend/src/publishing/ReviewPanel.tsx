import { useQuery, useQueryClient } from "@tanstack/react-query"
import { ArrowLeft, LoaderCircle } from "lucide-react"
import { useEffect, useRef, useState } from "react"

import type { PostOut } from "@/api/generated"
import { endSentence, postQueryOptions } from "@/api/postDraft"
import { briefQueryKey } from "@/board/briefQuery"
import { refreshBoard } from "@/board/boardQuery"
import { Button } from "@/components/ui/button"
import {
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet"
import { Skeleton } from "@/components/ui/skeleton"

import { PostDraftFields } from "./PostDraftFields"
import { PostNotes } from "./PostNotes"
import { PostToChannelButton } from "./PostToChannelButton"
import { usePostFieldSaver } from "./usePostFieldSaver"
import { usePostToChannel } from "./usePostToChannel"
import { useWriteAgain } from "./useWriteAgain"

/**
 * What the sheet asks before it closes: the review saves what is unsaved, then calls `proceed`
 * when nothing is left, or asks the owner what to do.
 */
export type LeaveGuard = (proceed: () => void) => void

type ReviewPanelProps = {
  briefId: string
  topic: string
  /** Back to the topic's own panel. */
  onBack: () => void
  /** Lets the review hand the sheet its guard, for the X, Escape and outside click. */
  registerLeaveGuard: (guard: LeaveGuard | null) => void
}

/**
 * The review panel (it replaces the card panel's content in the same side sheet): the post Simone
 * wrote for a finished video, which the owner can change. It reads the post itself, and again
 * every 3 seconds while the draft is being written.
 */
export function ReviewPanel({
  briefId,
  topic,
  onBack,
  registerLeaveGuard,
}: ReviewPanelProps) {
  const post = useQuery(postQueryOptions(briefId))
  const heading = useRef<HTMLHeadingElement>(null)

  // The panel has just opened in place of the topic: the screen reader starts at its heading.
  useEffect(() => {
    heading.current?.focus()
  }, [])

  return (
    <>
      <SheetHeader className="gap-2 pr-12">
        {post.data === undefined ? <BackButton onBack={onBack} /> : null}
        <SheetTitle
          ref={heading}
          tabIndex={-1}
          data-review-heading
          className="font-serif text-lg leading-snug font-medium text-ink outline-none"
        >
          Review post
        </SheetTitle>
        <SheetDescription className="text-sm break-words text-ink-soft">
          {topic}
        </SheetDescription>
      </SheetHeader>
      {post.data !== undefined ? (
        <ReviewForm
          key={briefId}
          briefId={briefId}
          post={post.data}
          onBack={onBack}
          registerLeaveGuard={registerLeaveGuard}
        />
      ) : post.isError ? (
        <div
          role="alert"
          className="mx-4 mb-6 flex flex-col items-start gap-3 rounded-lg border border-hairline bg-surface px-4 py-3.5"
        >
          <p className="text-sm text-ink">Couldn't load the post</p>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => void post.refetch()}
          >
            Retry
          </Button>
        </div>
      ) : (
        <div
          aria-busy="true"
          aria-label="Loading the post"
          className="flex flex-col gap-3 px-4 pb-6"
        >
          <Skeleton className="h-8 w-full bg-surface motion-reduce:animate-none" />
          <Skeleton className="h-32 w-full bg-surface motion-reduce:animate-none" />
        </div>
      )}
    </>
  )
}

function BackButton({
  onBack,
  disabled = false,
}: {
  onBack: () => void | Promise<void>
  disabled?: boolean
}) {
  return (
    <Button
      type="button"
      variant="ghost"
      size="sm"
      className="-ml-2 self-start"
      disabled={disabled}
      onClick={() => void onBack()}
    >
      <ArrowLeft aria-hidden="true" />
      Back to the topic
    </Button>
  )
}

/**
 * Once the draft has finished, the card's cost and the panel's own cost line change, so both
 * are read again (the panel's brief is otherwise kept for good).
 */
function useRefreshCostsWhenDraftFinishes(briefId: string, post: PostOut) {
  const queryClient = useQueryClient()
  const wasWriting = useRef(post.draft_status === "writing")
  useEffect(() => {
    const isWriting = post.draft_status === "writing"
    if (wasWriting.current && !isWriting) {
      void queryClient.invalidateQueries({ queryKey: briefQueryKey(briefId) })
      void refreshBoard(queryClient)
    }
    wasWriting.current = isWriting
  }, [briefId, post.draft_status, queryClient])
}

/**
 * Reloading or closing the tab with unsaved text asks the browser for its own "leave site?" box.
 * The listener exists only while something is unsaved.
 */
function useWarnBeforeTabCloses(somethingIsUnsaved: boolean) {
  useEffect(() => {
    if (!somethingIsUnsaved) return
    function askBrowserToWarn(event: BeforeUnloadEvent) {
      event.preventDefault()
    }
    window.addEventListener("beforeunload", askBrowserToWarn)
    return () => window.removeEventListener("beforeunload", askBrowserToWarn)
  }, [somethingIsUnsaved])
}

function ReviewForm({
  briefId,
  post,
  onBack,
  registerLeaveGuard,
}: {
  briefId: string
  post: PostOut
  onBack: () => void
  registerLeaveGuard: (guard: LeaveGuard | null) => void
}) {
  const saver = usePostFieldSaver(briefId, post)
  const writeAgain = useWriteAgain(briefId, saver)
  const postToChannel = usePostToChannel(briefId, post.channel_name, saver)
  const [leaveQuestion, setLeaveQuestion] = useState<{
    proceed: () => void
  } | null>(null)
  const form = useRef<HTMLDivElement>(null)
  // Set synchronously, so a second press of a close button while saving changes nothing.
  const checkingBeforeLeaving = useRef(false)
  // While the question is up, more close presses don't try the failed save again.
  const questionIsUp = useRef(false)
  const writing = post.draft_status === "writing"
  // Once the button is pressed, what was approved can't change.
  const sentToYouTube = post.status !== "draft" || postToChannel.sending
  useRefreshCostsWhenDraftFinishes(briefId, post)
  useWarnBeforeTabCloses(saver.hasUnsavedWork)

  // Leaving saves first. With nothing unsaved it leaves at once; with something left that can't
  // be saved, it stays and asks, so typed text is never thrown away silently.
  async function saveThenLeave(proceed: () => void) {
    if (checkingBeforeLeaving.current || questionIsUp.current) return
    if (!saver.hasUnsavedChanges()) {
      proceed()
      return
    }
    checkingBeforeLeaving.current = true
    const nothingLeft = await saver.flush()
    checkingBeforeLeaving.current = false
    if (nothingLeft) proceed()
    else {
      questionIsUp.current = true
      setLeaveQuestion({ proceed })
    }
  }

  useEffect(() => {
    registerLeaveGuard(saveThenLeave)
    return () => registerLeaveGuard(null)
  })

  function keepEditing() {
    questionIsUp.current = false
    setLeaveQuestion(null)
    form.current
      ?.querySelector<HTMLElement>('[aria-invalid="true"], input, textarea')
      ?.focus()
  }

  function leaveWithoutSaving() {
    const question = leaveQuestion
    questionIsUp.current = false
    setLeaveQuestion(null)
    saver.discardChanges()
    question?.proceed()
  }

  return (
    <div ref={form} className="flex flex-col gap-5 px-4 pb-8">
      <div className="flex items-center justify-between gap-3">
        <BackButton onBack={() => saveThenLeave(onBack)} />
        <div className="flex items-center gap-1.5 text-sm text-ink-soft">
          {/* Only "Writing…" is announced; saving and saved stay quiet, failures are alerts. */}
          <span role="status" className="flex items-center gap-1.5">
            {writing && (
              <>
                <LoaderCircle
                  aria-hidden="true"
                  className="size-3.5 motion-safe:animate-spin"
                />
                Writing…
              </>
            )}
          </span>
          {!writing && saver.status.kind === "saving" && <span>Saving…</span>}
          {!writing && saver.status.kind === "saved" && <span>Saved</span>}
        </div>
      </div>

      {leaveQuestion !== null && (
        <LeaveQuestion
          reasons={saver.unsavedReasons}
          onKeepEditing={keepEditing}
          onLeave={leaveWithoutSaving}
        />
      )}

      {post.draft_status === "failed" && (
        <p
          role="alert"
          className="rounded-lg border border-hairline bg-failed-tint px-2.5 py-2 text-sm text-failed-ink"
        >
          {failedDraftSentence(post.draft_failure_reason)}
        </p>
      )}

      <PostDraftFields
        post={post}
        saver={saver}
        locked={writing || writeAgain.sending || sentToYouTube}
      />

      {saver.status.kind === "failed" && (
        <div
          role="alert"
          className="flex flex-col items-start gap-2 rounded-lg border border-hairline bg-failed-tint px-2.5 py-2 text-sm text-failed-ink"
        >
          <p>{`Not saved. ${endSentence(saver.status.sentence)} What you typed is still here.`}</p>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => void saver.flush()}
          >
            Try saving again
          </Button>
        </div>
      )}

      <PostNotes post={post} />

      {post.status === "draft" && (
        <WriteAgainSection
          writeAgain={writeAgain}
          disabled={writing || postToChannel.sending}
        />
      )}

      <PostToChannelButton
        post={post}
        postToChannel={postToChannel}
        disabled={writing || writeAgain.sending}
      />
    </div>
  )
}

/** One sentence that is true for a first draft (the topic as title) and a later one alike. */
function failedDraftSentence(reason: string | null): string {
  const next = "Press Write again, or write the text yourself below."
  if (reason === null || reason.trim() === "")
    return `Simone couldn't write the draft. ${next}`
  const withoutFinalStop = reason.trim().replace(/\.+$/, "")
  return `Simone couldn't write the draft: ${withoutFinalStop}. ${next}`
}

/** Asked inside the panel when closing would drop text that couldn't be saved. */
function LeaveQuestion({
  reasons,
  onKeepEditing,
  onLeave,
}: {
  reasons: string[]
  onKeepEditing: () => void
  onLeave: () => void
}) {
  const question = useRef<HTMLDivElement>(null)
  useEffect(() => {
    question.current?.focus()
    question.current?.scrollIntoView?.({ block: "nearest" })
  }, [])
  return (
    <div
      ref={question}
      role="group"
      aria-label="Leave without saving?"
      tabIndex={-1}
      className="flex flex-col items-start gap-2 rounded-lg border border-failed bg-failed-tint px-2.5 py-2 text-sm text-failed-ink outline-none"
    >
      <p>Your changes aren't saved.</p>
      {reasons.map((reason) => (
        <p key={reason}>{reason}</p>
      ))}
      <div className="flex flex-wrap gap-2">
        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={onKeepEditing}
        >
          Keep editing
        </Button>
        <Button type="button" variant="ghost" size="sm" onClick={onLeave}>
          Leave without saving
        </Button>
      </div>
    </div>
  )
}

function WriteAgainSection({
  writeAgain,
  disabled,
}: {
  writeAgain: ReturnType<typeof useWriteAgain>
  disabled: boolean
}) {
  return (
    <div className="flex flex-col items-start gap-2">
      {writeAgain.asking ? (
        <div
          role="group"
          aria-label="Write again?"
          className="flex flex-col items-start gap-2 rounded-lg border border-hairline bg-surface px-2.5 py-2"
        >
          <p className="text-sm text-ink">
            You've changed this text. Writing again replaces your changes with a
            new draft.
          </p>
          <div className="flex flex-wrap gap-2">
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={writeAgain.sending}
              onClick={() => void writeAgain.confirm()}
            >
              Replace my changes
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={writeAgain.decline}
            >
              Keep my text
            </Button>
          </div>
        </div>
      ) : (
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={disabled || writeAgain.sending}
          onClick={() => void writeAgain.start()}
        >
          {writeAgain.sending && (
            <LoaderCircle
              aria-hidden="true"
              className="motion-safe:animate-spin"
            />
          )}
          Write again
        </Button>
      )}
      {writeAgain.failure !== null && (
        <p role="alert" className="text-xs text-failed-ink">
          {writeAgain.failure}
        </p>
      )}
    </div>
  )
}
