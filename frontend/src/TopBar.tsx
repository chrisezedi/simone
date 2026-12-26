import type { ReactNode } from "react"

import { cn } from "@/lib/utils"

import { ColorThemeButton } from "./ColorThemeButton"
import type { Page } from "./navigation"
import { PageLink } from "./PageLink"

const PAGE_NAMES: ReadonlyArray<{ page: Page; name: string }> = [
  { page: "board", name: "Board" },
  { page: "connected-accounts", name: "Connected accounts" },
]

type TopBarProps = {
  /** The page being shown. */
  page: Page
  /** Opens another page. Without it the bar has no links. */
  onNavigate?: (page: Page) => void
  /** On the right, e.g. Add topic. */
  actions?: ReactNode
}

/** The top of every page, kept quiet: Simone's name, the pages, light or dark, and the page's main button. */
export function TopBar({ page, onNavigate, actions }: TopBarProps) {
  // The board has no other title, so there the name is the page's heading.
  const Name = page === "board" ? "h1" : "p"
  return (
    <header className="flex min-h-14 shrink-0 flex-wrap items-center gap-x-6 gap-y-2 px-4 pt-2.5 pb-1 sm:px-5">
      <Name
        tabIndex={page === "board" ? -1 : undefined}
        className="font-wordmark text-2xl leading-none font-black text-ink italic outline-none"
      >
        Simone
      </Name>
      {onNavigate !== undefined && (
        <nav aria-label="Pages" className="flex gap-1">
          {PAGE_NAMES.map((link) => (
            <PageLink
              key={link.page}
              page={link.page}
              isCurrent={link.page === page}
              onNavigate={onNavigate}
              className={cn(
                "rounded-md px-2.5 py-1.5 outline-none focus-visible:ring-2 focus-visible:ring-ring",
                link.page === page
                  ? "font-semibold text-ink"
                  : "text-ink-soft hover:text-ink"
              )}
            >
              {link.name}
            </PageLink>
          ))}
        </nav>
      )}
      <div className="ml-auto flex items-center gap-2">
        <ColorThemeButton />
        {actions}
      </div>
    </header>
  )
}
