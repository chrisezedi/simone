import { useMutation, useQueryClient } from "@tanstack/react-query"
import { LoaderCircle } from "lucide-react"
import { useRef, useState } from "react"

import {
  ScriptRefusedError,
  postWriteScript,
  writeScriptFailureMessage,
} from "@/api/writeScript"
import { Button } from "@/components/ui/button"

import { refreshBoard } from "./boardQuery"
import type { ScriptAction } from "./cardDisplay"

type ScriptButtonProps = {
  briefId: string
  /** "Write script" on a ready brief, "Retry" on a failed script. */
  action: ScriptAction
}

/**
 * Asks Simone to write a card's script (`POST /briefs/{id}/script`), then refreshes the board so
 * the card shows "Writing script…" and the poll starts. The API's refusal, in its own words, is
 * shown under the button.
 */
export function ScriptButton({ briefId, action }: ScriptButtonProps) {
  const queryClient = useQueryClient()
  const writeScript = useMutation({
    mutationFn: () => postWriteScript(briefId),
  })
  const [failure, setFailure] = useState<string | null>(null)
  const [sending, setSending] = useState(false)
  // Set synchronously, so a double click can't ask (and pay) twice.
  const lock = useRef(false)

  async function send() {
    if (lock.current) return
    lock.current = true
    setSending(true)
    setFailure(null)
    try {
      await writeScript.mutateAsync()
      await refreshBoard(queryClient)
    } catch (error) {
      setFailure(writeScriptFailureMessage(error))
      // A refusal means the board is out of date (e.g. another tab already pressed the button),
      // so show what the brief is really doing now.
      if (error instanceof ScriptRefusedError) await refreshBoard(queryClient)
    } finally {
      lock.current = false
      setSending(false)
    }
  }

  return (
    <div className="flex flex-col items-start gap-1.5">
      <Button
        type="button"
        variant="outline"
        size="sm"
        disabled={sending}
        onClick={() => void send()}
      >
        {sending && (
          <LoaderCircle
            aria-hidden="true"
            className="motion-safe:animate-spin"
          />
        )}
        {action}
      </Button>
      {failure !== null && (
        <p role="alert" className="text-xs text-failed-ink">
          {failure}
        </p>
      )}
    </div>
  )
}
