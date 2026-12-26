import {
  VideoRefusedError,
  makeVideoFailureMessage,
  postMakeVideo,
} from "@/api/makeVideo"

import { CardActionButton } from "./CardActionButton"
import type { VideoAction } from "./cardDisplay"

type VideoButtonProps = {
  briefId: string
  /** "Make video" on a script-ready card with no video; "Retry (allows $4 more)" on a failed one. */
  action: VideoAction
}

/** Asks Simone to make a card's video (`POST /briefs/{id}/video`); it waits its turn. */
export function VideoButton({ briefId, action }: VideoButtonProps) {
  return (
    <CardActionButton
      label={action}
      look="next step"
      send={() => postMakeVideo(briefId)}
      failureMessage={makeVideoFailureMessage}
      isRefusal={(error) => error instanceof VideoRefusedError}
    />
  )
}
