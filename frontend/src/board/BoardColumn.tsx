import type { ReactNode } from "react"

import { cn } from "@/lib/utils"

type BoardColumnProps = {
  id: string
  title: string
  count: number
  /** Controls under or beside the title, e.g. the Issues filter. */
  toolbar?: ReactNode
  empty: ReactNode
  children: ReactNode
  isEmpty: boolean
  /** The stage may fold to a strip: it is empty, and the rest of the board isn't. */
  canFold: boolean
  isFolded: boolean
  onToggleFold: () => void
  /** Twice as wide as the others, for two cards side by side. */
  isWide?: boolean
}

/** One stage of the board: its name, its count and its cards, or a slim strip while it is empty. */
export function BoardColumn({
  id,
  title,
  count,
  toolbar,
  empty,
  children,
  isEmpty,
  canFold,
  isFolded,
  onToggleFold,
  isWide = false,
}: BoardColumnProps) {
  const headingId = `${id}-heading`
  // Side by side: capped at the row's height and allowed to shrink (min-h-0), so the card list
  // scrolls instead of the column growing.
  return (
    <section
      aria-labelledby={headingId}
      data-wide={isWide}
      className={cn(
        "relative flex min-w-0 flex-col rounded-xl bg-surface text-ink-soft shadow-column md:min-h-0",
        isFolded
          ? "md:w-11 md:shrink-0"
          : cn(
              "gap-1.5 pt-2.5",
              isWide
                ? "md:min-w-[26rem] md:flex-[2.07_1_0]"
                : "md:min-w-47 md:flex-1"
            )
      )}
    >
      <div
        className={cn(
          "flex shrink-0 items-center gap-x-2 gap-y-1",
          isFolded
            ? "px-3.5 py-2 md:flex-col-reverse md:justify-end md:gap-3 md:px-0 md:py-3.5"
            : "min-h-8 flex-wrap px-3.5"
        )}
      >
        <h2
          id={headingId}
          className={cn(
            "text-[0.9375rem] text-ink",
            isFolded
              ? "font-medium md:[writing-mode:vertical-rl]"
              : "leading-8 font-semibold tracking-[-0.005em]"
          )}
        >
          {canFold ? (
            // While folded its ::after covers the strip, so a click anywhere on it opens it.
            <button
              type="button"
              aria-expanded={!isFolded}
              onClick={onToggleFold}
              className={cn(
                "cursor-pointer rounded-md outline-none focus-visible:ring-[3px] focus-visible:ring-ring",
                isFolded && "after:absolute after:inset-0"
              )}
            >
              {title}
            </button>
          ) : (
            title
          )}
        </h2>
        <span
          className={cn("text-sm tabular-nums", isFolded && "font-semibold")}
        >
          {count}
          <span className="sr-only">{count === 1 ? " topic" : " topics"}</span>
        </span>
        {!isFolded && toolbar !== undefined && (
          <div className={isWide ? "ml-auto" : "basis-full"}>{toolbar}</div>
        )}
      </div>
      {isFolded ? null : isEmpty ? (
        <div className="flex flex-col items-center gap-3 px-4 py-8 text-center text-sm">
          {empty}
        </div>
      ) : (
        // The card list is its own scroll area when the columns sit side by side, and focusable
        // so the keyboard can scroll it. The rows reach the column's edges, so the list is clipped to
        // its rounded bottom corners, and focus rings are drawn inside (inset-ring) to stay whole.
        <div
          role="group"
          aria-label={`${title} cards`}
          tabIndex={0}
          className="flex flex-col divide-y divide-hairline overflow-hidden rounded-b-xl outline-none focus-visible:inset-ring-2 focus-visible:inset-ring-ring/60 md:min-h-0 md:overflow-y-auto"
        >
          {children}
        </div>
      )}
    </section>
  )
}
