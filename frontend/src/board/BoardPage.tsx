import { useState } from "react"

import { AddTopicButton, AddTopicDialog } from "./AddTopic"
import { Board } from "./Board"

/** The board with its Add topic box. */
export function BoardPage() {
  const [adding, setAdding] = useState(false)
  const openAddTopic = () => setAdding(true)

  return (
    <>
      <Board
        headerActions={<AddTopicButton onClick={openAddTopic} />}
        emptyResearchingAction={
          <AddTopicButton onClick={openAddTopic} variant="outline" />
        }
      />
      <AddTopicDialog open={adding} onOpenChange={setAdding} />
    </>
  )
}
