import {
  StopRefusedError,
  postStopVideo,
  stopVideoFailureMessage,
} from "@/api/stopVideo"

import { CardActionButton } from "./CardActionButton"
import type { StopAction } from "./cardDisplay"

type StopVideoButtonProps = {
  briefId: string
  /** "Stop", while the card's video waits or is being made. */
  action: StopAction
}

/** Stops a card's video (`POST /briefs/{id}/video/stop`); nothing paid is cut off halfway. */
export function StopVideoButton({ briefId, action }: StopVideoButtonProps) {
  return (
    <CardActionButton
      label={action}
      send={() => postStopVideo(briefId)}
      failureMessage={stopVideoFailureMessage}
      isRefusal={(error) => error instanceof StopRefusedError}
    />
  )
}
