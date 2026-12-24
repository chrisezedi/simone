import {
  MoveToIssuesRefusedError,
  moveToIssuesFailureMessage,
  postMoveToIssues,
} from "@/api/moveToIssues"

import { CardActionButton } from "./CardActionButton"

type MoveToIssuesButtonProps = {
  briefId: string
}

/**
 * Move to Issues on a card (`POST /briefs/{id}/move-to-issues`): the card then waits under Issues
 * to be looked at, keeping its own buttons. A quiet button, so it doesn't compete with the card's
 * main action.
 */
export function MoveToIssuesButton({ briefId }: MoveToIssuesButtonProps) {
  return (
    <CardActionButton
      label="Move to Issues"
      look="quiet"
      send={() => postMoveToIssues(briefId)}
      failureMessage={moveToIssuesFailureMessage}
      isRefusal={(error) => error instanceof MoveToIssuesRefusedError}
    />
  )
}
