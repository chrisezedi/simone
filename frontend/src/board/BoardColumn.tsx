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
      className="flex min-w-0 flex-1 flex-col gap-3 rounded-xl bg-muted/50 p-3"
    >
      <div className="flex flex-col gap-2">
        <div className="flex items-baseline gap-2">
          <h2 id={headingId} className="font-heading text-base font-medium">
            {title}
          </h2>
          <span className="text-sm text-muted-foreground">
            {count} {count === 1 ? "topic" : "topics"}
          </span>
        </div>
        {toolbar}
      </div>
      {isEmpty ? (
        <div className="flex flex-col items-center gap-3 rounded-lg border border-dashed p-6 text-center text-sm text-muted-foreground">
          {empty}
        </div>
      ) : (
        <div className="flex flex-col gap-2">{children}</div>
      )}
    </section>
  )
}
