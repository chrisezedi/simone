import { useQuery } from "@tanstack/react-query"
import { useEffect, useRef, type ReactNode } from "react"

import type { BriefSummaryOut } from "@/api/generated"
import { cn } from "@/lib/utils"
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet"

import { useBoardSnapshot } from "./boardQuery"
import { briefQueryOptions } from "./briefQuery"
import { BriefDetail, FailedFactsDetail } from "./BriefDetail"
import { OwnerNoteBox } from "./OwnerNoteBox"
import {
  angleShown,
  displayFor,
  firstAngleLine,
  hasPassedBrief,
  isActiveState,
  offersMoveToIssues,
} from "./cardDisplay"
import { MoveToIssuesButton } from "./MoveToIssuesButton"
import type { Page } from "@/navigation"
import type { PublishNotice } from "@/publishing/PublishFlowContext"
import { PublishNoticeLine } from "@/publishing/PublishNoticeLine"
import { ReviewPanel, type LeaveGuard } from "@/publishing/ReviewPanel"

import { StateBadge } from "./StateBadge"
import {
  dayAndTime,
  finishedLine,
  startedAgo,
  timePerStage,
  useNow,
} from "./time"

type SummaryPanelProps = {
  /** The selected card. The panel keeps only its id and reads the card from the cached list. */
  id: string | null
  open: boolean
  onOpenChange: (open: boolean) => void
  /** The topic's own panel, or the review of its post in the same sheet. */
  showing: "topic" | "review"
  /** Back from the review to the topic's panel. */
  onBackToTopic: () => void
  /** A sentence about Publish for the video, shown at the top when it is placed there. */
  notice?: PublishNotice | null
  /** Opens another page (the review links to Connected accounts). */
  onNavigate?: (page: Page) => void
}

/**
 * The side panel for one card (spec, "Summary panel"). It reads the card from the same cached
 * list as the board, so every refresh updates it; if the card leaves the list, it says so. A
 * passed brief's panel is wider and shows the brief itself (and its script, once written) below
 * the summary.
 */
export function SummaryPanel({
  id,
  open,
  onOpenChange,
  showing,
  onBackToTopic,
  notice = null,
  onNavigate,
}: SummaryPanelProps) {
  const board = useBoardSnapshot()
  const item = board.data?.items.find((candidate) => candidate.id === id)
  // A passed brief (ready, or any state after it) gets the wider panel with the brief itself.
  const passed = item !== undefined && hasPassedBrief(item.card.state)
  const reviewing = item !== undefined && showing === "review"
  useFocusPublishWhenReviewCloses(reviewing)

  // Closing the review saves first and asks when something can't be saved; the sheet stays open
  // until the review says it may close.
  const leaveGuard = useRef<LeaveGuard | null>(null)
  function registerLeaveGuard(guard: LeaveGuard | null) {
    leaveGuard.current = guard
  }
  function closeOnlyAfterReviewSavesOrAsks(nextOpen: boolean) {
    if (!nextOpen && reviewing && leaveGuard.current !== null) {
      leaveGuard.current(() => onOpenChange(false))
      return
    }
    onOpenChange(nextOpen)
  }

  return (
    <Sheet open={open} onOpenChange={closeOnlyAfterReviewSavesOrAsks}>
      <SheetContent
        // Opening straight onto the review (a return from Google): start at its heading.
        initialFocus={() =>
          document.querySelector<HTMLElement>("[data-review-heading]") ?? true
        }
        className={cn(
          "overflow-y-auto shadow-[-8px_0_32px_rgb(27_36_48/0.08)] data-[side=right]:w-full motion-reduce:transition-none data-[side=right]:sm:w-3/4",
          passed || reviewing
            ? "data-[side=right]:sm:max-w-2xl"
            : "data-[side=right]:sm:max-w-md"
        )}
      >
        {item === undefined ? (
          board.data === undefined ? (
            <LoadingTopic />
          ) : (
            <NotOnBoard />
          )
        ) : reviewing ? (
          <ReviewPanel
            key={item.id}
            briefId={item.id}
            topic={item.topic}
            onBack={onBackToTopic}
            registerLeaveGuard={registerLeaveGuard}
            onNavigate={onNavigate}
          />
        ) : (
          <>
            <Summary
              item={item}
              notice={
                notice?.briefId === item.id &&
                notice.placement === "top_of_panel"
                  ? notice
                  : null
              }
            />
            {/* Under the script when there is a brief, else under the summary (owner,
                2026-12-24). Keyed by the card, so unsaved typing never carries over. */}
            {passed ? (
              <BriefDetail
                id={item.id}
                card={item.card}
                belowScript={<NoteBoxFor key={item.id} item={item} />}
              />
            ) : (
              <NoteBoxFor key={item.id} item={item} />
            )}
            {item.card.state === "failed_checks" && (
              <FailedFactsDetail id={item.id} />
            )}
          </>
        )}
      </SheetContent>
    </Sheet>
  )
}

function NoteBoxFor({ item }: { item: BriefSummaryOut }) {
  return (
    <OwnerNoteBox
      briefId={item.id}
      savedNote={item.card.note ?? null}
      savedAddressed={item.card.note_addressed ?? false}
    />
  )
}

/**
 * A passed brief's answer to its question, for the summary: read from the same cached
 * `GET /briefs/{id}` as the brief below it, so it costs no extra request. `null` until it loads,
 * and for a brief with no answer (made before angle first).
 */
function useMainAnswer(
  item: BriefSummaryOut
): { label: string; text: string } | null {
  const passed = hasPassedBrief(item.card.state)
  const brief = useQuery({
    ...briefQueryOptions(item.id, isActiveState(item.card.state)),
    enabled: passed,
  })
  const doc = brief.data?.brief
  if (!passed || doc === undefined || doc === null || doc.answer === null)
    return null
  return {
    label: doc.answer_is_checked ? "Main answer" : "Answer",
    text: doc.answer.text,
  }
}

/**
 * Back from the review to the topic: focus goes to Publish, the button that opened it, or to the
 * topic's heading once the video is posted everywhere and Publish is gone.
 */
function useFocusPublishWhenReviewCloses(reviewing: boolean) {
  const wasReviewing = useRef(reviewing)
  useEffect(() => {
    if (wasReviewing.current && !reviewing)
      (
        document.querySelector<HTMLElement>("[data-publish-button]") ??
        document.querySelector<HTMLElement>("[data-topic-heading]")
      )?.focus()
    wasReviewing.current = reviewing
  }, [reviewing])
}

function LoadingTopic() {
  return (
    <SheetHeader className="pr-12">
      <SheetTitle className="text-ink">Loading…</SheetTitle>
      <SheetDescription className="sr-only">
        Waiting for the board to load
      </SheetDescription>
    </SheetHeader>
  )
}

function NotOnBoard() {
  return (
    <SheetHeader className="pr-12">
      <SheetTitle className="text-ink">Not on the board</SheetTitle>
      <SheetDescription>This topic is no longer on the board</SheetDescription>
    </SheetHeader>
  )
}

function Summary({
  item,
  notice,
}: {
  item: BriefSummaryOut
  notice: PublishNotice | null
}) {
  const now = useNow()
  const { card } = item
  const running = card.state === "running"
  const display = displayFor(card.state)
  const angle = angleShown(
    card.angle_question,
    card.angle_source,
    card.angle_attempt
  )
  // After Simone's second try, the first angle and why it didn't work, passed or failed.
  const firstAngle = firstAngleLine(
    card.first_angle_question,
    card.first_angle_failure
  )
  const mainAnswer = useMainAnswer(item)
  const stageTimes = timePerStage(card.times)

  return (
    <>
      <SheetHeader className="gap-3 pr-12">
        <SheetTitle
          tabIndex={-1}
          data-topic-heading
          className="font-serif text-lg leading-snug font-medium break-words text-ink outline-none"
        >
          {item.topic}
        </SheetTitle>
        <SheetDescription className="sr-only">
          Summary of this topic: {display.word}
        </SheetDescription>
        <StateBadge card={card} />
        {offersMoveToIssues(card) && (
          <div className="self-start">
            <MoveToIssuesButton briefId={item.id} />
          </div>
        )}
      </SheetHeader>
      {notice !== null && (
        <div className="px-4 pb-4">
          <PublishNoticeLine notice={notice} />
        </div>
      )}
      <dl className="grid gap-4 px-4 pb-4">
        {angle !== null && (
          <Row term={angle.label}>
            <span className="block">{angle.question}</span>
            {firstAngle !== null && (
              <span className="mt-1 block text-ink-soft">{firstAngle}</span>
            )}
          </Row>
        )}
        {mainAnswer !== null && (
          <Row term={mainAnswer.label}>{mainAnswer.text}</Row>
        )}
        {running && <Row term="Status">{display.word}</Row>}
        {card.reason !== null && <Row term="Reason">{card.reason}</Row>}
        <Row term="Time">
          <span className="block">Started {dayAndTime(item.created_at)}</span>
          {running ? (
            <span className="block">{startedAgo(item.created_at, now)}</span>
          ) : (
            item.finished_at !== null && (
              <span className="block">
                {finishedLine(item.created_at, item.finished_at)}
              </span>
            )
          )}
        </Row>
        {stageTimes !== null && <Row term="Time per stage">{stageTimes}</Row>}
        <Row term="Facts">
          {card.fact_count === null ? "–" : String(card.fact_count)}
        </Row>
      </dl>
    </>
  )
}

function Row({ term, children }: { term: string; children: ReactNode }) {
  return (
    <div className="grid gap-1">
      <dt className="text-xs font-medium text-ink-soft">{term}</dt>
      <dd className="text-sm text-ink">{children}</dd>
    </div>
  )
}
