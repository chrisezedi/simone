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
  return (
    <section
      aria-labelledby={headingId}
      className="flex min-w-0 flex-1 flex-col gap-4 rounded-2xl border border-hairline bg-desk p-2.5 sm:p-4"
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
        <div className="flex flex-col gap-2.5">{children}</div>
      )}
    </section>
  )
}
