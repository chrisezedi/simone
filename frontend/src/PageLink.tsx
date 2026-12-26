import type { MouseEvent, ReactNode } from "react"

import { addressForPage, type Page } from "./navigation"

type PageLinkProps = {
  page: Page
  onNavigate: (page: Page) => void
  /** This is the page already open. */
  isCurrent?: boolean
  className?: string
  children: ReactNode
}

/**
 * A real link to a page. A plain click opens the page without reloading; a click with a modifier
 * key (a new tab) is left to the browser, which uses the link's address.
 */
export function PageLink({
  page,
  onNavigate,
  isCurrent = false,
  className,
  children,
}: PageLinkProps) {
  function open(event: MouseEvent<HTMLAnchorElement>) {
    const modified =
      event.metaKey || event.ctrlKey || event.shiftKey || event.altKey
    if (event.defaultPrevented || event.button !== 0 || modified) return
    event.preventDefault()
    onNavigate(page)
  }

  return (
    <a
      href={addressForPage(
        page,
        window.location.pathname,
        window.location.search
      )}
      onClick={open}
      aria-current={isCurrent ? "page" : undefined}
      className={className}
    >
      {children}
    </a>
  )
}
