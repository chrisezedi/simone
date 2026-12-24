import type { CardOut } from "@/api/generated"
import { cn } from "@/lib/utils"

import { badgeText, displayFor, type Tone } from "./cardDisplay"
import { StateIcon } from "./StateIcon"

/** Each tone's look: the card's left accent, its badge, and the colour of its icon alone. */
export const TONE_CLASSES: Record<
  Tone,
  { card: string; badge: string; icon: string }
> = {
  orange: {
    card: "border-l-running",
    badge: "bg-running-tint text-running-ink",
    icon: "text-running",
  },
  red: {
    card: "border-l-failed",
    badge: "bg-failed-tint text-failed-ink",
    icon: "text-failed",
  },
  grey: {
    card: "border-l-idle",
    badge: "bg-idle-tint text-idle-ink",
    icon: "text-idle",
  },
  green: {
    card: "border-l-ready",
    badge: "bg-ready-tint text-ready-ink",
    icon: "text-ready",
  },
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
        "inline-flex w-fit items-center gap-1.5 rounded-md py-0.5 pr-2 pl-1.5 text-xs font-medium",
        TONE_CLASSES[display.tone].badge,
        className
      )}
    >
      <StateIcon name={display.icon} className="size-3.5" />
      {badgeText(card)}
    </span>
  )
}
