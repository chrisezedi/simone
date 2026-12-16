import { useRef } from "react"

import { ConnectedAccountsPage } from "@/accounts/ConnectedAccountsPage"
import { BoardPage } from "@/board/BoardPage"

import { usePage } from "./navigation"
import { useFocusHeadingWhenPageChanges } from "./useFocusHeadingWhenPageChanges"

export function App() {
  const { page, goTo } = usePage()
  const main = useRef<HTMLElement>(null)
  useFocusHeadingWhenPageChanges(page, main)

  return (
    <main ref={main} className="min-h-svh bg-background">
      {page === "board" ? (
        <BoardPage onNavigate={goTo} />
      ) : (
        <ConnectedAccountsPage onNavigate={goTo} />
      )}
    </main>
  )
}

export default App
