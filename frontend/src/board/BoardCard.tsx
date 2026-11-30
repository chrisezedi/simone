import { memo } from "react"

import type { BriefSummaryOut } from "@/api/generated"
import { cn } from "@/lib/utils"

import { badgeText, cardLabel, displayFor } from "./cardDisplay"
import { StateBadge, TONE_CLASSES } from "./StateBadge"
import { StateIcon } from "./StateIcon"
import { StepTrack } from "./StepTrack"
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
  const ready = card.state === "ready"
  // Running and ready cards are the ones to look at; the rest recede.
  const active = running || ready
  const facts = factLine(card.fact_count)

  const body = (
    <>
      <div className="flex items-start justify-between gap-3">
        <h3
          className={cn(
            "font-serif text-lg font-medium tracking-[-0.005em] break-words",
            active ? "text-ink" : "text-ink-muted"
          )}
        >
          {item.topic}
        </h3>
        {running && (
          <StateIcon
            name={display.icon}
            className={cn("mt-1 size-3.5", tone.icon)}
          />
        )}
      </div>
      {running ? (
        // Track beside the label on a wide card, above it on a narrow one (same on every card).
        <div className="flex flex-col items-start gap-1.5 @md:flex-row @md:items-center @md:gap-2.5">
          <StepTrack step={card.step} />
          <span className="text-xs font-medium text-ink">
            {badgeText(card)}
          </span>
        </div>
      ) : ready ? null : (
        // A receded card: its badge with the fact count beside it, then the reason.
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <StateBadge card={card} />
          {facts !== null && (
            <span className="text-xs text-ink-soft">{facts}</span>
          )}
        </div>
      )}
      {card.reason !== null && (
        <p className="text-sm text-ink-soft">{card.reason}</p>
      )}
      {(running || ready) && (
        <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-ink-soft">
          {ready && (
            <span className="inline-flex items-center gap-1 font-medium text-ready-ink">
              <StateIcon name={display.icon} className="size-3.5" />
              Verified
            </span>
          )}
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
        "@container rounded-lg border border-hairline text-card-foreground motion-safe:transition-[border-color,box-shadow] motion-safe:duration-150",
        active
          ? cn(
              "border-l-2 bg-surface shadow-[0_1px_2px_rgb(27_36_48/0.05)]",
              tone.card
            )
          : "bg-surface/70",
        // A quiet border change for clickable cards; the left accent keeps its colour.
        onOpen !== undefined &&
          "hover:border-y-hairline-strong hover:border-r-hairline-strong",
        onOpen !== undefined && !active && "hover:border-l-hairline-strong"
      )}
    >
      {onOpen === undefined ? (
        <div className="flex flex-col gap-2.5 px-4 py-3.5">{body}</div>
      ) : (
        <button
          type="button"
          aria-label={label}
          aria-haspopup="dialog"
          onClick={() => onOpen(item.id)}
          className="flex w-full flex-col gap-2.5 rounded-lg px-4 py-3.5 text-left outline-none focus-visible:ring-[3px] focus-visible:ring-ring/40"
        >
          {body}
        </button>
      )}
    </article>
  )
})
