import {
  RetryResearchRefusedError,
  postRetryResearch,
  retryResearchFailureMessage,
} from "@/api/retryResearch"

import { CardActionButton } from "./CardActionButton"

type RetryResearchButtonProps = {
  briefId: string
}

/**
 * Retry on a research card that didn't pass (`POST /briefs/{id}/retry`): Simone researches the
 * topic again, and the new run takes this card's place on the board.
 */
export function RetryResearchButton({ briefId }: RetryResearchButtonProps) {
  return (
    <CardActionButton
      label="Retry"
      look="next step"
      send={() => postRetryResearch(briefId)}
      failureMessage={retryResearchFailureMessage}
      isRefusal={(error) => error instanceof RetryResearchRefusedError}
    />
  )
}
