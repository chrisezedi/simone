import type { ReactNode } from "react"

type BoardColumnProps = {
  id: string
  title: string
  count: number
  /** Controls under the title, e.g. the Researching filter. */
  toolbar?: ReactNode
  empty: ReactNode
  children: ReactNode
  isEmpty: boolean
}

export function BoardColumn({
  id,
  title,
  count,
  toolbar,
  empty,
  children,
  isEmpty,
}: BoardColumnProps) {
  const headingId = `${id}-heading`
  // Side by side: capped at the row's height (the row uses items-start, so columns don't
  // stretch) and allowed to shrink (min-h-0), so the card list scrolls instead of the column
  // growing.
  return (
    <section
      aria-labelledby={headingId}
      className="flex min-w-0 flex-1 flex-col gap-4 rounded-2xl border border-hairline bg-desk p-2.5 sm:p-4 md:max-h-full md:min-h-0 md:min-w-52 md:p-3"
    >
      <div className="flex flex-col gap-3 px-1.5 pt-1 sm:px-1 sm:pt-0">
        <div className="flex items-baseline justify-between gap-2">
          <h2
            id={headingId}
            className="text-[0.9375rem] font-semibold tracking-[-0.005em] text-ink"
          >
            {title}
          </h2>
          <span className="text-xs text-ink-soft tabular-nums">
            {count} {count === 1 ? "topic" : "topics"}
          </span>
        </div>
        {toolbar}
      </div>
      {isEmpty ? (
        <div className="flex flex-col items-center gap-3 rounded-lg border border-dashed border-hairline-strong px-6 py-8 text-center text-sm text-ink-soft">
          {empty}
        </div>
      ) : (
        // The card list is its own scroll area when the columns sit side by side, and focusable
        // so the keyboard can scroll it. overflow-y-auto would clip the cards' borders and focus
        // rings at the edges, so p-1 adds a little room inside and -m-1 cancels it outside,
        // keeping the cards lined up with the column heading.
        <div
          role="group"
          aria-label={`${title} cards`}
          tabIndex={0}
          className="-m-1 flex flex-col gap-2.5 rounded-lg p-1 outline-none focus-visible:ring-[3px] focus-visible:ring-ring/40 md:min-h-0 md:overflow-y-auto"
        >
          {children}
        </div>
      )}
    </section>
  )
}
