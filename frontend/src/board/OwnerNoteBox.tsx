import { useQueryClient, type QueryClient } from "@tanstack/react-query"
import { LoaderCircle } from "lucide-react"
import { useEffect, useId, useRef, useState, type RefObject } from "react"

import type { BriefListOut, CardOut } from "@/api/generated"
import {
  OWNER_NOTE_MAX_CHARACTERS,
  putOwnerNote,
  saveNoteFailureMessage,
  type OwnerNote,
} from "@/api/ownerNote"
import { Button } from "@/components/ui/button"
import { Textarea } from "@/components/ui/textarea"
import { cn } from "@/lib/utils"

import { boardQueryKey, refreshBoard } from "./boardQuery"
import { Section } from "./PanelSection"

type OwnerNoteBoxProps = {
  briefId: string
  /** The note as the server last saved it; `null` when the card has none. */
  savedNote: string | null
  /** Whether the saved note was ticked Addressed. */
  savedAddressed: boolean
}

/**
 * "Your note" in a card's panel: one note per card for Claude to read, a Save button, and an
 * Addressed tick that saves at once, together with the box's text. A rewritten note is saved as
 * not addressed, and typing left unsaved is saved when the box goes away. Only the owner's
 * unsaved typing is kept here; everything
 * else is the server's copy from the board's list, so the board's polling updates the box but
 * never wipes what is being typed.
 */
export function OwnerNoteBox({
  briefId,
  savedNote,
  savedAddressed,
}: OwnerNoteBoxProps) {
  const queryClient = useQueryClient()
  const boxId = useId()
  // `null` while the box shows the saved note; the typed text once the owner edits it.
  const [unsavedText, setUnsavedText] = useState<string | null>(null)
  // The tick being sent, shown until the server's answer arrives.
  const [addressedBeingSent, setAddressedBeingSent] = useState<boolean | null>(
    null
  )
  const [sending, setSending] = useState(false)
  const [failure, setFailure] = useState<string | null>(null)
  const [justSaved, setJustSaved] = useState(false)
  // The note being sent while a save is on its way, `null` otherwise. Set synchronously, so a
  // double click can't send twice.
  const saveInFlight = useRef<OwnerNote | null>(null)

  const savedText = savedNote ?? ""
  const shownText = unsavedText ?? savedText
  const shownAddressed = addressedBeingSent ?? savedAddressed
  const hasSavedNote = savedNote !== null

  useSaveUnsavedTypingWhenTheBoxGoesAway({
    briefId,
    unsavedText,
    savedText,
    savedAddressed,
    saveInFlight,
  })
  useAskBeforeLeavingThePageWithUnsavedTyping(
    unsavedText !== null && unsavedText.trim() !== savedText
  )

  async function sendNoteToServer(note: OwnerNote) {
    if (saveInFlight.current !== null) return
    saveInFlight.current = note
    setSending(true)
    setFailure(null)
    setJustSaved(false)
    try {
      const savedCard = await putOwnerNote(briefId, note)
      // The saved card goes into the board's list first, so the box never flashes the old note.
      putCardOnBoard(queryClient, briefId, savedCard)
      // Typing that went on while the note was saving stays unsaved.
      setUnsavedText((current) => (current === note.text ? null : current))
      setJustSaved(true)
      void refreshBoard(queryClient)
    } catch (error) {
      setFailure(saveNoteFailureMessage(error))
    } finally {
      saveInFlight.current = null
      setSending(false)
      setAddressedBeingSent(null)
    }
  }

  function saveTypedNote() {
    void sendNoteToServer({
      text: shownText,
      addressed: addressedAfterSavingText(shownText, savedText, savedAddressed),
    })
  }

  function saveAddressedTick(addressed: boolean) {
    setAddressedBeingSent(addressed)
    // The box's text goes with the tick, so words typed since the last save aren't lost.
    void sendNoteToServer({ text: shownText, addressed })
  }

  return (
    <div className="border-t border-hairline px-4 pt-5 pb-6">
      <Section title="Your note">
        <label htmlFor={boxId} className="sr-only">
          Your note
        </label>
        <Textarea
          id={boxId}
          value={shownText}
          data-addressed={shownAddressed ? "true" : "false"}
          placeholder="What went wrong, or what to change"
          maxLength={OWNER_NOTE_MAX_CHARACTERS}
          onChange={(event) => {
            setUnsavedText(event.target.value)
            setJustSaved(false)
          }}
          className={cn(
            "text-ink",
            // An addressed note is greyed out: it has been dealt with.
            shownAddressed && "bg-quiet-grey-strong text-ink-soft"
          )}
        />
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={sending}
            onClick={saveTypedNote}
          >
            {sending && (
              <LoaderCircle
                aria-hidden="true"
                className="motion-safe:animate-spin"
              />
            )}
            Save note
          </Button>
          <label
            className={cn(
              "inline-flex items-center gap-2 text-sm",
              hasSavedNote ? "text-ink" : "text-ink-soft"
            )}
          >
            <input
              type="checkbox"
              checked={shownAddressed}
              // The server clears the tick with the note, so there is nothing to tick until one is saved.
              disabled={!hasSavedNote || sending}
              onChange={(event) => saveAddressedTick(event.target.checked)}
              className="size-4 accent-brand-ink"
            />
            Addressed
          </label>
          {justSaved && unsavedText === null && (
            <span role="status" className="text-xs text-ink-soft">
              Saved
            </span>
          )}
        </div>
        {failure !== null && (
          <p role="alert" className="text-xs text-failed-ink">
            {failure}
          </p>
        )}
      </Section>
    </div>
  )
}

/**
 * Whether a note saved with the Save button stays ticked Addressed: only when its text is the
 * saved note's, unchanged. A rewritten note is a new note, so it is saved as not addressed.
 */
function addressedAfterSavingText(
  textToSave: string,
  savedText: string,
  savedAddressed: boolean
): boolean {
  return textToSave.trim() === savedText ? savedAddressed : false
}

type UnsavedTypingWhenTheBoxGoesAway = {
  briefId: string
  unsavedText: string | null
  savedText: string
  savedAddressed: boolean
  saveInFlight: RefObject<OwnerNote | null>
}

/**
 * Saves the owner's unsaved typing when the note box goes away (the panel closes, another card
 * opens, or the panel turns to the post review), so it is never lost. The save is sent and not
 * waited for; if it fails, the board's next refresh shows what the server has. Nothing is sent
 * when there is no unsaved typing, when that same text is already being saved, or when the box
 * was emptied: closing never deletes a note (the Save button does, on purpose).
 */
function useSaveUnsavedTypingWhenTheBoxGoesAway({
  briefId,
  unsavedText,
  savedText,
  savedAddressed,
  saveInFlight,
}: UnsavedTypingWhenTheBoxGoesAway) {
  const queryClient = useQueryClient()
  const latest = useRef({ unsavedText, savedText, savedAddressed })
  useEffect(() => {
    latest.current = { unsavedText, savedText, savedAddressed }
  })
  useEffect(
    () => () => {
      const { unsavedText, savedText, savedAddressed } = latest.current
      if (unsavedText === null || unsavedText.trim() === savedText) return
      if (unsavedText.trim() === "") return
      if (saveInFlight.current?.text === unsavedText) return
      const note: OwnerNote = {
        text: unsavedText,
        addressed: addressedAfterSavingText(
          unsavedText,
          savedText,
          savedAddressed
        ),
      }
      putOwnerNote(briefId, note).then(
        (savedCard) => {
          putCardOnBoard(queryClient, briefId, savedCard)
          void refreshBoard(queryClient)
        },
        () => {
          // Nothing to show it on: the box is gone. The board's refresh shows the server's note.
        }
      )
    },
    [briefId, queryClient, saveInFlight]
  )
}

/**
 * While there is unsaved typing, the browser asks before the page is left (closed, reloaded, or
 * sent to Google sign-in by Publish), because closing the box can't save it in time then.
 */
function useAskBeforeLeavingThePageWithUnsavedTyping(
  hasUnsavedTyping: boolean
) {
  useEffect(() => {
    if (!hasUnsavedTyping) return
    function askBeforeLeaving(event: BeforeUnloadEvent) {
      event.preventDefault()
    }
    window.addEventListener("beforeunload", askBeforeLeaving)
    return () => window.removeEventListener("beforeunload", askBeforeLeaving)
  }, [hasUnsavedTyping])
}

/** Puts the card the server answered with into the board's cached list, in place of the old one. */
function putCardOnBoard(
  queryClient: QueryClient,
  briefId: string,
  savedCard: CardOut
) {
  queryClient.setQueryData<BriefListOut>(boardQueryKey, (list) =>
    list === undefined
      ? undefined
      : {
          ...list,
          items: list.items.map((item) =>
            item.id === briefId ? { ...item, card: savedCard } : item
          ),
        }
  )
}
