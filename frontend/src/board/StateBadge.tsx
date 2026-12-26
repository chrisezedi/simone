import type { CardOut } from "@/api/generated"
import { cn } from "@/lib/utils"

import { badgeText, displayFor, type Tone } from "./cardDisplay"
import { StateIcon } from "./StateIcon"

/**
 * Each tone's text colour. Working and good share the brand colour on purpose: the icon tells them
 * apart. Only a failure gets the red.
 */
const TONE_CLASSES: Record<Tone, string> = {
  working: "text-brand-ink",
  failed: "text-failed-ink",
  neutral: "text-ink-soft",
  good: "text-brand-ink",
}

type BadgeCard = Pick<CardOut, "step"> & { state: string }

/** The state's icon and words ("Step 3 of 10: Extracting claims", "Ready", …) in its colour. */
export function StateBadge({
  card,
  className,
}: {
  card: BadgeCard
  className?: string
}) {
  const display = displayFor(card.state)
  return (
    <span
      className={cn(
        "inline-flex w-fit items-center gap-1.5 text-xs font-medium",
        TONE_CLASSES[display.tone],
        className
      )}
    >
      <StateIcon name={display.icon} className="size-3.5" />
      {badgeText(card)}
    </span>
  )
}
