import type { ReactNode } from "react"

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
import { BriefDetail, FailedFactsDetail } from "./BriefDetail"
import {
  angleShown,
  displayFor,
  firstAngleLine,
  hasPassedBrief,
} from "./cardDisplay"
import { StateBadge } from "./StateBadge"
import { dayAndTime, finishedLine, startedAgo, useNow } from "./time"

type SummaryPanelProps = {
  /** The selected card. The panel keeps only its id and reads the card from the cached list. */
  id: string | null
  open: boolean
  onOpenChange: (open: boolean) => void
}

/**
 * The side panel for one card (spec, "Summary panel"). It reads the card from the same cached
 * list as the board, so every refresh updates it; if the card leaves the list, it says so. A
 * passed brief's panel is wider and shows the brief itself (and its script, once written) below
 * the summary.
 */
export function SummaryPanel({ id, open, onOpenChange }: SummaryPanelProps) {
  const board = useBoardSnapshot()
  const item = board.data?.items.find((candidate) => candidate.id === id)
  // A passed brief (ready, or any state after it) gets the wider panel with the brief itself.
  const passed = item !== undefined && hasPassedBrief(item.card.state)

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent
        className={cn(
          "overflow-y-auto shadow-[-8px_0_32px_rgb(27_36_48/0.08)] data-[side=right]:w-full motion-reduce:transition-none data-[side=right]:sm:w-3/4",
          passed
            ? "data-[side=right]:sm:max-w-2xl"
            : "data-[side=right]:sm:max-w-md"
        )}
      >
        {item === undefined ? (
          <NotOnBoard />
        ) : (
          <>
            <Summary item={item} />
            {passed && <BriefDetail id={item.id} cardState={item.card.state} />}
            {item.card.state === "failed_checks" && (
              <FailedFactsDetail id={item.id} />
            )}
          </>
        )}
      </SheetContent>
    </Sheet>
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

function Summary({ item }: { item: BriefSummaryOut }) {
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

  return (
    <>
      <SheetHeader className="gap-3 pr-12">
        <SheetTitle className="font-serif text-lg leading-snug font-medium break-words text-ink">
          {item.topic}
        </SheetTitle>
        <SheetDescription className="sr-only">
          Summary of this topic: {display.word}
        </SheetDescription>
        <StateBadge card={card} />
      </SheetHeader>
      <dl className="grid gap-4 px-4 pb-4">
        {angle !== null && (
          <Row term={angle.label}>
            <span className="block">{angle.question}</span>
            {firstAngle !== null && (
              <span className="mt-1 block text-ink-soft">{firstAngle}</span>
            )}
          </Row>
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
