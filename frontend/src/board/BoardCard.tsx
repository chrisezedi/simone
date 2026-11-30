import { memo } from "react"

import type { BriefSummaryOut } from "@/api/generated"
import { cn } from "@/lib/utils"

import { cardLabel, displayFor } from "./cardDisplay"
import { StateBadge, TONE_CLASSES } from "./StateBadge"
import { startedAgo } from "./time"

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
  const label = cardLabel(item.topic, card)
  const tone = TONE_CLASSES[display.tone]
  const running = card.state === "running"
  const facts = factLine(card.fact_count)

  const body = (
    <>
      <h3 className="leading-snug font-medium break-words">{item.topic}</h3>
      <StateBadge card={card} />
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
      aria-label={label}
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
          aria-label={label}
          aria-haspopup="dialog"
          onClick={() => onOpen(item.id)}
          className="flex w-full flex-col gap-2 rounded-lg p-3 text-left outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50"
        >
          {body}
        </button>
      )}
    </article>
  )
})
