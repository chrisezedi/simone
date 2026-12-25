import type { ReactNode } from "react"

import { cn } from "@/lib/utils"

type BoardColumnProps = {
  id: string
  title: string
  count: number
  /** Beside the count, e.g. "Ready to post". */
  tag?: ReactNode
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
  tag,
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
        "relative flex min-w-0 flex-col md:min-h-0",
        isFolded
          ? "rounded-[0.625rem] bg-desk text-ink-soft hover:text-ink md:w-10 md:shrink-0 md:self-stretch"
          : cn(
              "gap-2.5 md:max-h-full",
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
            ? "px-3.5 py-2 md:flex-col-reverse md:justify-end md:gap-3 md:px-0 md:py-3"
            : "min-h-8 flex-wrap"
        )}
      >
        <h2
          id={headingId}
          className={cn(
            "text-[0.9375rem]",
            isFolded
              ? "font-medium md:[writing-mode:vertical-rl]"
              : "leading-8 font-semibold tracking-[-0.005em] text-ink"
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
          className={cn(
            "text-sm tabular-nums",
            isFolded ? "font-semibold" : "text-ink-soft"
          )}
        >
          {count}
          <span className="sr-only">{count === 1 ? " topic" : " topics"}</span>
        </span>
        {!isFolded && tag}
        {!isFolded && toolbar !== undefined && (
          <div className={isWide ? "ml-auto" : "basis-full"}>{toolbar}</div>
        )}
      </div>
      {isFolded ? null : isEmpty ? (
        <div className="flex flex-col items-center gap-3 rounded-[0.625rem] bg-desk px-6 py-8 text-center text-sm text-ink-soft">
          {empty}
        </div>
      ) : (
        // The card list is its own scroll area when the columns sit side by side, and focusable
        // so the keyboard can scroll it. overflow-y-auto would clip the cards' shadows and focus
        // rings at the edges, so p-1 adds a little room inside and -m-1 cancels it outside,
        // keeping the cards lined up with the column heading.
        <div
          role="group"
          aria-label={`${title} cards`}
          tabIndex={0}
          className="-m-1 flex flex-col gap-3.5 rounded-lg p-1 pb-6 outline-none focus-visible:ring-[3px] focus-visible:ring-ring/40 md:min-h-0 md:overflow-y-auto"
        >
          {children}
        </div>
      )}
    </section>
  )
}
