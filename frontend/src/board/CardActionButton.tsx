import { useQueryClient } from "@tanstack/react-query"
import { LoaderCircle } from "lucide-react"
import { useRef, useState } from "react"

import { Button } from "@/components/ui/button"

import { refreshBoard } from "./boardQuery"

type CardActionButtonProps = {
  /** The button's words, e.g. "Write script" or "Make video". */
  label: string
  /** Sends the request; resolves once the API has taken it. */
  send: () => Promise<void>
  /** The line shown under the button when `send` fails. */
  failureMessage: (error: unknown) => string
  /** The API refused (rather than not answering), so the board may be out of date. */
  isRefusal: (error: unknown) => boolean
}

/**
 * A card's button that asks Simone for paid work (research, a script, a video), then refreshes the
 * board so the card shows the work under way and the poll starts. What went wrong is shown under
 * it.
 */
export function CardActionButton({
  label,
  send,
  failureMessage,
  isRefusal,
}: CardActionButtonProps) {
  const queryClient = useQueryClient()
  const [failure, setFailure] = useState<string | null>(null)
  const [sending, setSending] = useState(false)
  // Set synchronously, so a double click can't ask (and pay) twice.
  const lock = useRef(false)

  async function press() {
    if (lock.current) return
    lock.current = true
    setSending(true)
    setFailure(null)
    try {
      await send()
      await refreshBoard(queryClient)
    } catch (error) {
      setFailure(failureMessage(error))
      // A refusal means the board is out of date (e.g. another tab already pressed the button),
      // so show what the brief is really doing now.
      if (isRefusal(error)) await refreshBoard(queryClient)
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
        onClick={() => void press()}
      >
        {sending && (
          <LoaderCircle
            aria-hidden="true"
            className="motion-safe:animate-spin"
          />
        )}
        {label}
      </Button>
      {failure !== null && (
        <p role="alert" className="text-xs text-failed-ink">
          {failure}
        </p>
      )}
    </div>
  )
}
