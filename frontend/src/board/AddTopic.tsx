import { useMutation, useQueryClient } from "@tanstack/react-query"
import { LoaderCircle, Plus } from "lucide-react"
import { useId, useRef, useState, type FormEvent } from "react"

import { addTopicFailureMessage, postTopic } from "@/api/addTopic"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"

import { boardQueryKey, canAddTopic, useBoardSnapshot } from "./boardQuery"

type AddTopicButtonProps = {
  onClick: () => void
  variant?: "default" | "outline"
}

/** Opens the Add topic box. Disabled while the board can't reach Simone. */
export function AddTopicButton({
  onClick,
  variant = "default",
}: AddTopicButtonProps) {
  const board = useBoardSnapshot()
  return (
    <Button
      type="button"
      variant={variant}
      onClick={onClick}
      disabled={!canAddTopic(board)}
      className="h-9 gap-1.5 px-3.5"
    >
      <Plus aria-hidden="true" />
      Add topic
    </Button>
  )
}

type AddTopicDialogProps = {
  open: boolean
  onOpenChange: (open: boolean) => void
}

/**
 * The Add topic box (spec, "Add topic"). The only check here is "not empty"; the API is the
 * judge of a valid topic and its words for a refusal are shown as they come.
 */
export function AddTopicDialog({ open, onOpenChange }: AddTopicDialogProps) {
  const board = useBoardSnapshot()
  const queryClient = useQueryClient()
  const addTopic = useMutation({
    mutationFn: (topic: string) => postTopic(topic),
  })
  const [topic, setTopic] = useState("")
  const [failure, setFailure] = useState<string | null>(null)
  const [sending, setSending] = useState(false)
  // Set synchronously, so a second click or Enter in the same moment can't start a second paid run.
  const lock = useRef(false)
  const inputId = useId()
  const failureId = useId()

  const reachable = canAddTopic(board)
  const running =
    board.data?.items.filter((item) => item.card.state === "running").length ??
    0
  const canSend = topic.trim() !== "" && reachable && !sending

  async function send(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (lock.current || !canSend) return
    lock.current = true
    setSending(true)
    setFailure(null)
    try {
      await addTopic.mutateAsync(topic)
    } catch (error) {
      setFailure(addTopicFailureMessage(error))
      lock.current = false
      setSending(false)
      return
    }
    // The brief is saved before the 202, so this refresh already holds its card. The box closes
    // once it's done, even if it failed: the run has started, and an open box invites a repeat.
    await queryClient.invalidateQueries({ queryKey: boardQueryKey })
    lock.current = false
    setSending(false)
    setTopic("")
    onOpenChange(false)
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        // While a topic is being sent, the box stays open so its answer can't be hidden.
        if (!next && lock.current) return
        onOpenChange(next)
      }}
    >
      <DialogContent className="gap-5 p-5 motion-reduce:animate-none! sm:max-w-md">
        <form onSubmit={send} className="grid gap-5">
          <DialogHeader className="gap-1.5">
            <DialogTitle className="text-[1.0625rem] leading-tight font-semibold tracking-[-0.005em] text-ink">
              Add a topic
            </DialogTitle>
            <DialogDescription>
              Simone researches it and writes a brief.
            </DialogDescription>
          </DialogHeader>
          <div className="grid gap-2">
            <label htmlFor={inputId} className="text-xs font-medium text-ink">
              Topic
            </label>
            <Input
              id={inputId}
              value={topic}
              onChange={(event) => {
                setTopic(event.target.value)
                setFailure(null)
              }}
              placeholder="e.g. How bees choose a new home"
              autoComplete="off"
              aria-invalid={failure !== null}
              aria-describedby={failure !== null ? failureId : undefined}
              className="h-10 rounded-lg bg-surface px-3 text-sm placeholder:text-ink-soft/70"
            />
            {failure !== null && (
              <p
                id={failureId}
                role="alert"
                className="text-xs text-failed-ink"
              >
                {failure}
              </p>
            )}
            {!reachable && (
              <p className="text-xs text-ink-soft">
                Topics can't be added while the board can't reach Simone.
              </p>
            )}
            <p className="text-xs text-ink-soft">{running} running now</p>
          </div>
          <DialogFooter className="-mx-5 -mb-5 bg-paper px-5 py-3.5">
            <Button type="submit" disabled={!canSend} className="h-9 px-4">
              {sending ? (
                <>
                  <LoaderCircle
                    aria-hidden="true"
                    data-testid="sending-spinner"
                    className="motion-safe:animate-spin"
                  />
                  Adding…
                </>
              ) : (
                "Add"
              )}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
