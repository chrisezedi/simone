import { useEffect, useRef } from "react"

import type { PublishNotice } from "./PublishFlowContext"

/**
 * One notice sentence, announced to screen readers (an alert for a problem, a status otherwise).
 * When it appears it is scrolled into view if it is off screen, so a refusal under the Publish
 * button is never hidden below the edge of the panel.
 */
export function PublishNoticeLine({
  notice,
}: {
  notice: Pick<PublishNotice, "text" | "isProblem">
}) {
  const line = useRef<HTMLParagraphElement>(null)
  useEffect(() => {
    line.current?.scrollIntoView?.({ block: "nearest" })
  }, [notice])

  return (
    <p
      ref={line}
      role={notice.isProblem ? "alert" : "status"}
      className={
        notice.isProblem ? "text-xs text-failed-ink" : "text-xs text-ink-soft"
      }
    >
      {notice.text}
    </p>
  )
}
