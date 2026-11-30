import type { ReactNode } from "react"

import type { BriefSummaryOut } from "@/api/generated"
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet"

import { useBoardSnapshot } from "./boardQuery"
import { displayFor } from "./cardDisplay"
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
 * list as the board, so every refresh updates it; if the card leaves the list, it says so.
 */
export function SummaryPanel({ id, open, onOpenChange }: SummaryPanelProps) {
  const board = useBoardSnapshot()
  const item = board.data?.items.find((candidate) => candidate.id === id)

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent className="gap-0 shadow-[-8px_0_32px_rgb(27_36_48/0.08)] data-[side=right]:w-full motion-reduce:transition-none data-[side=right]:sm:w-3/4 data-[side=right]:sm:max-w-md">
        {item === undefined ? <NotOnBoard /> : <Summary item={item} />}
      </SheetContent>
    </Sheet>
  )
}

function NotOnBoard() {
  return (
    <SheetHeader className="px-6 pt-6 pr-14">
      <SheetTitle className="font-serif text-[1.375rem] leading-tight font-medium text-ink">
        Not on the board
      </SheetTitle>
      <SheetDescription>This topic is no longer on the board</SheetDescription>
    </SheetHeader>
  )
}

function Summary({ item }: { item: BriefSummaryOut }) {
  const now = useNow()
  const { card } = item
  const running = card.state === "running"
  const display = displayFor(card.state)

  return (
    <>
      <SheetHeader className="gap-3 border-b border-hairline px-6 pt-6 pr-14 pb-5">
        <SheetTitle className="font-serif text-[1.375rem] leading-tight font-medium tracking-[-0.01em] break-words text-ink">
          {item.topic}
        </SheetTitle>
        <SheetDescription className="sr-only">
          Summary of this topic: {display.word}
        </SheetDescription>
        <StateBadge card={card} />
      </SheetHeader>
      <dl className="grid gap-5 px-6 pt-5 pb-6">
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
