import { memo } from "react"

import type { BriefSummaryOut } from "@/api/generated"
import { cn } from "@/lib/utils"

import { badgeText, displayFor, type Tone } from "./cardDisplay"
import { StateIcon } from "./StateIcon"
import { startedAgo } from "./time"

const TONE_CLASSES: Record<Tone, { card: string; badge: string }> = {
  orange: {
    card: "border-l-orange-500",
    badge:
      "bg-orange-100 text-orange-900 dark:bg-orange-950 dark:text-orange-200",
  },
  red: {
    card: "border-l-red-600",
    badge: "bg-red-100 text-red-900 dark:bg-red-950 dark:text-red-200",
  },
  grey: {
    card: "border-l-zinc-400",
    badge: "bg-zinc-100 text-zinc-800 dark:bg-zinc-800 dark:text-zinc-200",
  },
  green: {
    card: "border-l-green-600",
    badge: "bg-green-100 text-green-900 dark:bg-green-950 dark:text-green-200",
  },
}

type BoardCardProps = {
  item: BriefSummaryOut
  /** Current time in ms, for "Started N min ago". */
  now: number
  /** Opens the summary panel (part 2). Without it the card is not interactive. */
  onOpen?: (id: string) => void
}

function factLine(factCount: number | null): string | null {
  if (factCount === null) return null
  return factCount === 1 ? "1 fact" : `${factCount} facts`
}

/** One topic. Renders from `card` alone; the state's look comes from `displayFor`. */
export const BoardCard = memo(function BoardCard({
  item,
  now,
  onOpen,
}: BoardCardProps) {
  const { card } = item
  const display = displayFor(card.state)
  const badge = badgeText(card)
  const tone = TONE_CLASSES[display.tone]
  const running = card.state === "running"
  const facts = factLine(card.fact_count)

  const body = (
    <>
      <h3 className="leading-snug font-medium break-words">{item.topic}</h3>
      <span
        className={cn(
          "inline-flex w-fit items-center gap-1.5 rounded-full px-2 py-0.5 text-xs font-medium",
          tone.badge
        )}
      >
        <StateIcon name={display.icon} />
        {badge}
      </span>
      {card.reason !== null && (
        <p className="text-sm text-muted-foreground">{card.reason}</p>
      )}
      {(running || facts !== null) && (
        <p className="flex flex-wrap gap-x-3 text-xs text-muted-foreground">
          {running && <span>{startedAgo(item.created_at, now)}</span>}
          {facts !== null && <span>{facts}</span>}
        </p>
      )}
    </>
  )

  return (
    <article
      aria-label={`${item.topic}: ${badge}`}
      data-tone={display.tone}
      data-state={card.state}
      className={cn(
        "rounded-lg border border-l-4 bg-card text-card-foreground shadow-xs",
        tone.card
      )}
    >
      {onOpen === undefined ? (
        <div className="flex flex-col gap-2 p-3">{body}</div>
      ) : (
        <button
          type="button"
          onClick={() => onOpen(item.id)}
          className="flex w-full flex-col gap-2 rounded-lg p-3 text-left outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50"
        >
          {body}
        </button>
      )}
    </article>
  )
})
