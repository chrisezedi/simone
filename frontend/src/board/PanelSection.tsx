import { useId, type ReactNode } from "react"

/** A titled part of the brief's panel (Summary, Facts, Script, Video...). */
export function Section({
  title,
  children,
}: {
  title: string
  /** The content, or a function given the heading's id (for a list labelled by it). */
  children: ReactNode | ((labelId: string) => ReactNode)
}) {
  const labelId = useId()
  return (
    <section className="flex flex-col gap-2.5">
      <h3
        id={labelId}
        className="font-serif text-base leading-snug font-medium text-ink"
      >
        {title}
      </h3>
      {typeof children === "function" ? children(labelId) : children}
    </section>
  )
}
