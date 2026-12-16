import { useCallback, useEffect, useRef, useState } from "react"

import { buttonVariants } from "@/components/ui/button"
import type { Page } from "@/navigation"
import { PageLink } from "@/PageLink"
import { sendThisTabTo } from "@/browserAddress"
import { PublishFlowContext } from "@/publishing/PublishFlowContext"
import { useCarryOnAfterLogin } from "@/publishing/useCarryOnAfterLogin"
import { useCreatePublishFlow } from "@/publishing/useCreatePublishFlow"

import { AddTopicButton, AddTopicDialog } from "./AddTopic"
import { Board } from "./Board"
import { SummaryPanel } from "./SummaryPanel"

/** What the side sheet shows: the topic's own panel, or the review of its post. */
type Showing = "topic" | "review"
type Panel = { id: string | null; open: boolean; showing: Showing }

type BoardPageProps = {
  /** Opens another page. Without it the header has no link to Connected accounts. */
  onNavigate?: (page: Page) => void
  /** Sends this tab to Google's login. Replaced in tests, which can't leave the page. */
  sendTabTo?: (address: string) => void
}

/** The board with its Add topic box, the summary panel and the link to Connected accounts. */
export function BoardPage({
  onNavigate,
  sendTabTo = sendThisTabTo,
}: BoardPageProps) {
  const [adding, setAdding] = useState(false)
  // The id stays after closing, so the panel keeps its content while it slides away.
  const [panel, setPanel] = useState<Panel>({
    id: null,
    open: false,
    showing: "topic",
  })
  const openAddTopic = useCallback(() => setAdding(true), [])
  // Stable, because every card is memoised on its props.
  const openCard = useCallback(
    (id: string) => setPanel({ id, open: true, showing: "topic" }),
    []
  )
  // Publish can take a while. The review opens only if that video's panel is still the one open,
  // so it never appears over something else the owner moved on to.
  const openReview = useCallback(
    (id: string) =>
      setPanel((current) =>
        current.open && current.id === id
          ? { ...current, showing: "review" }
          : current
      ),
    []
  )
  const backToTopic = useCallback(
    () => setPanel((current) => ({ ...current, showing: "topic" })),
    []
  )
  // What is open right now, for an answer that arrives later (see `mayLeaveForGoogle`). Null once
  // this page is gone.
  const whatIsOpen = useRef<{
    panelId: string | null
    panelOpen: boolean
    addingTopic: boolean
  } | null>(null)
  useEffect(() => {
    whatIsOpen.current = {
      panelId: panel.id,
      panelOpen: panel.open,
      addingTopic: adding,
    }
    return () => {
      whatIsOpen.current = null
    }
  }, [panel.id, panel.open, adding])
  // The tab may only leave for Google when that video's panel is still the one open and no other
  // dialog (Add topic) is open, so a late "login needed" never throws away what the owner is doing.
  const mayLeaveForGoogle = useCallback((briefId: string) => {
    const open = whatIsOpen.current
    return (
      open !== null &&
      open.panelOpen &&
      open.panelId === briefId &&
      !open.addingTopic
    )
  }, [])
  const publishing = useCreatePublishFlow(
    sendTabTo,
    openReview,
    mayLeaveForGoogle
  )
  useCarryOnAfterLogin(publishing, openCard)
  const setPanelOpen = useCallback(
    (open: boolean) => setPanel((current) => ({ ...current, open })),
    []
  )

  return (
    <PublishFlowContext value={publishing.flow}>
      <Board
        headerActions={
          <div className="flex flex-wrap items-center gap-2">
            {onNavigate !== undefined && (
              <PageLink
                page="connected-accounts"
                onNavigate={onNavigate}
                className={buttonVariants({
                  variant: "outline",
                  className: "h-9 border-hairline-strong bg-surface px-3.5",
                })}
              >
                Connected accounts
              </PageLink>
            )}
            <AddTopicButton onClick={openAddTopic} />
          </div>
        }
        emptyResearchingAction={
          <AddTopicButton onClick={openAddTopic} variant="outline" />
        }
        onOpenCard={openCard}
      />
      <AddTopicDialog open={adding} onOpenChange={setAdding} />
      <SummaryPanel
        id={panel.id}
        open={panel.open}
        onOpenChange={setPanelOpen}
        showing={panel.showing}
        onBackToTopic={backToTopic}
        notice={publishing.flow.notice}
      />
    </PublishFlowContext>
  )
}
