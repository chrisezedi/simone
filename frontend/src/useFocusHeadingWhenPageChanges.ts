import { useEffect, useRef, type RefObject } from "react"

import type { Page } from "./navigation"

/**
 * Moves keyboard focus to the page's heading when the page changes (not when it first loads), so
 * a screen reader announces the new page and the next Tab starts at its top.
 */
export function useFocusHeadingWhenPageChanges(
  page: Page,
  container: RefObject<HTMLElement | null>
): void {
  const previousPage = useRef(page)
  useEffect(() => {
    if (previousPage.current === page) return
    previousPage.current = page
    container.current?.querySelector("h1")?.focus()
  }, [page, container])
}
