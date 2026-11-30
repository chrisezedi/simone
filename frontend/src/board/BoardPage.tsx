import { useCallback, useState } from "react"

import { AddTopicButton, AddTopicDialog } from "./AddTopic"
import { Board } from "./Board"
import { SummaryPanel } from "./SummaryPanel"

type Panel = { id: string | null; open: boolean }

/** The board with its Add topic box and the summary panel. */
export function BoardPage() {
  const [adding, setAdding] = useState(false)
  // The id stays after closing, so the panel keeps its content while it slides away.
  const [panel, setPanel] = useState<Panel>({ id: null, open: false })
  const openAddTopic = useCallback(() => setAdding(true), [])
  // Stable, because every card is memoised on its props.
  const openCard = useCallback((id: string) => setPanel({ id, open: true }), [])
  const setPanelOpen = useCallback(
    (open: boolean) => setPanel((current) => ({ ...current, open })),
    []
  )

  return (
    <>
      <Board
        headerActions={<AddTopicButton onClick={openAddTopic} />}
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
      />
    </>
  )
}
