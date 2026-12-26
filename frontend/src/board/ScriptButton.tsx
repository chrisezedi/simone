import {
  ScriptRefusedError,
  postWriteScript,
  writeScriptFailureMessage,
} from "@/api/writeScript"

import { CardActionButton } from "./CardActionButton"
import type { ScriptAction } from "./cardDisplay"

type ScriptButtonProps = {
  briefId: string
  /** "Write script" on a ready brief, "Retry" on a failed script. */
  action: ScriptAction
}

/** Asks Simone to write a card's script (`POST /briefs/{id}/script`). */
export function ScriptButton({ briefId, action }: ScriptButtonProps) {
  return (
    <CardActionButton
      label={action}
      look="next step"
      send={() => postWriteScript(briefId)}
      failureMessage={writeScriptFailureMessage}
      isRefusal={(error) => error instanceof ScriptRefusedError}
    />
  )
}
