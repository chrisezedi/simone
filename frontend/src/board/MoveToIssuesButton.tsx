import { Flag } from "lucide-react"

import {
  MoveToIssuesRefusedError,
  moveToIssuesFailureMessage,
  postMoveToIssues,
} from "@/api/moveToIssues"

import { CardActionButton } from "./CardActionButton"

type MoveToIssuesButtonProps = {
  briefId: string
  /** On a card, a small flag with the words as its name; in the panel, the words. */
  asIcon?: boolean
}

/**
 * Move to Issues, on a card (a flag) or in its panel (the words) (`POST /briefs/{id}/move-to-issues`): the card then waits under Issues
 * to be looked at, keeping its own buttons. A quiet button, so it doesn't compete with the card's
 * main action.
 */
export function MoveToIssuesButton({
  briefId,
  asIcon = false,
}: MoveToIssuesButtonProps) {
  return (
    <CardActionButton
      label="Move to Issues"
      look="quiet"
      icon={asIcon ? <Flag aria-hidden="true" /> : undefined}
      send={() => postMoveToIssues(briefId)}
      failureMessage={moveToIssuesFailureMessage}
      isRefusal={(error) => error instanceof MoveToIssuesRefusedError}
    />
  )
}
