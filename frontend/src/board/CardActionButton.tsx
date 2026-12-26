import { useQueryClient } from "@tanstack/react-query"
import { LoaderCircle } from "lucide-react"
import { useRef, useState, type ReactNode } from "react"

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
  /**
   * "next step" for what moves the card on, in coloured words; "quiet" for a secondary action
   * that shouldn't draw the eye (Move to Issues).
   */
  look?: "next step" | "outlined" | "quiet"
  /** Shows this picture alone, whatever the `look`; `label` is then its name and hover text. */
  icon?: ReactNode
}

const BUTTON_VARIANT_FOR_LOOK = {
  "next step": "nextStep",
  outlined: "outline",
  quiet: "ghost",
} as const

/**
 * A card's button that asks Simone for something (paid work such as research, a script or a video,
 * or a move to Issues), then refreshes the board so the card shows the change and the poll starts.
 * What went wrong is shown under it.
 */
export function CardActionButton({
  label,
  send,
  failureMessage,
  isRefusal,
  look = "outlined",
  icon,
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

  const failureLine = failure !== null && (
    <p role="alert" className="basis-full text-xs text-failed-ink">
      {failure}
    </p>
  )

  if (icon !== undefined)
    // No box of its own: in the card's last line, the failure wraps onto a line below.
    return (
      <>
        <Button
          type="button"
          variant="ghost"
          size="icon-sm"
          aria-label={label}
          title={label}
          // Still takes clicks while disabled, so a second click can't reach the card behind it.
          className="relative z-10 -my-1 -mr-1.5 ml-auto text-ink-soft disabled:pointer-events-auto"
          disabled={sending}
          onClick={() => void press()}
        >
          {sending ? (
            <LoaderCircle
              aria-hidden="true"
              className="motion-safe:animate-spin"
            />
          ) : (
            icon
          )}
        </Button>
        {failureLine}
      </>
    )

  return (
    <div className="flex flex-col items-start gap-1.5">
      <Button
        type="button"
        variant={BUTTON_VARIANT_FOR_LOOK[look]}
        size="sm"
        // A quiet button lines its words up with the card's text, in the softer ink.
        className={look === "quiet" ? "-ml-3 text-ink-soft" : undefined}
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
      {failureLine}
    </div>
  )
}
