import type { CardOut } from "@/api/generated"
import { cn } from "@/lib/utils"

import { badgeText, displayFor, type Tone } from "./cardDisplay"
import { StateIcon } from "./StateIcon"

export const TONE_CLASSES: Record<Tone, { card: string; badge: string }> = {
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

type BadgeCard = Pick<CardOut, "step"> & { state: string }

/** The state's icon and words ("Step 3 of 8: Extracting claims", "Ready", …) in its colour. */
export function StateBadge({ card }: { card: BadgeCard }) {
  const display = displayFor(card.state)
  return (
    <span
      className={cn(
        "inline-flex w-fit items-center gap-1.5 rounded-full px-2 py-0.5 text-xs font-medium",
        TONE_CLASSES[display.tone].badge
      )}
    >
      <StateIcon name={display.icon} />
      {badgeText(card)}
    </span>
  )
}
