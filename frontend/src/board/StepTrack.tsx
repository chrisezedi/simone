import type { CardStep } from "@/api/generated"
import { cn } from "@/lib/utils"

/** Research has 10 board steps (`BOARD_STEPS` in the backend's `steps.py`); used only while a card is waiting and has no step yet. */
const STEPS_WHEN_WAITING = 10

/**
 * A running card's progress: one segment per step, filled up to and including the current one,
 * which is the strongest. Decorative: the label beside it and the card's name say the same.
 */
export function StepTrack({ step }: { step: CardStep | null }) {
  const total = step?.total ?? STEPS_WHEN_WAITING
  const current = step?.number ?? 0
  return (
    <span
      aria-hidden="true"
      data-testid="step-track"
      className="inline-flex shrink-0 items-center gap-[3px]"
    >
      {Array.from({ length: total }, (_, index) => {
        const number = index + 1
        return (
          <span
            key={number}
            className={cn(
              "h-1.5 w-3 rounded-[1.5px] motion-safe:transition-colors motion-safe:duration-500",
              number === current
                ? "bg-running"
                : number < current
                  ? "bg-running-done"
                  : "bg-running-track"
            )}
          />
        )
      })}
    </span>
  )
}
