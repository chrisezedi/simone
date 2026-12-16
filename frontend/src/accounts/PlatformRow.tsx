import type { ReactNode, RefObject } from "react"

type PlatformRowProps = {
  name: string
  /** Lets the row move keyboard focus to its heading when a button it held goes away. */
  headingRef?: RefObject<HTMLHeadingElement | null>
  children: ReactNode
}

/** One platform on the page: its name as a heading, then whatever it has to say. */
export function PlatformRow({ name, headingRef, children }: PlatformRowProps) {
  return (
    <li className="flex flex-col gap-3 rounded-lg border border-hairline bg-surface px-4 py-4">
      <h2
        ref={headingRef}
        tabIndex={-1}
        className="text-lg font-semibold text-ink outline-none"
      >
        {name}
      </h2>
      {children}
    </li>
  )
}

/** The platforms Simone can't post to yet: a name and "Coming later", no buttons. */
export function ComingLaterRow({ name }: { name: string }) {
  return (
    <PlatformRow name={name}>
      <p className="text-sm text-ink-soft">Coming later</p>
    </PlatformRow>
  )
}
