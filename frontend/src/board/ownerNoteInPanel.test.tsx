import { act, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { http, HttpResponse } from "msw"
import { afterEach, describe, expect, it } from "vitest"

import type { BriefListOut, CardOut } from "@/api/generated"
import { listHandler } from "@/mocks/handlers"
import {
  REASONS,
  briefItem,
  briefList,
  couldntFinishCard,
  withOwnerNote,
} from "@/mocks/fixtures"
import { renderWithQuery } from "@/test/renderBoard"
import { server } from "@/test/server"

import { boardQueryKey, refreshBoard } from "./boardQuery"
import { BoardPage } from "./BoardPage"

const TOPIC = "Lost cities of the Kalahari"

type SentNote = { text: string; addressed: boolean }

function isSentNote(value: unknown): value is SentNote {
  return (
    typeof value === "object" &&
    value !== null &&
    "text" in value &&
    typeof value.text === "string" &&
    "addressed" in value &&
    typeof value.addressed === "boolean"
  )
}

/**
 * A board with one card whose note lives on a pretend server: `PUT /briefs/{id}/note` saves the
 * note as the API would (trimmed; empty clears it) and the list then serves it. `sent` records
 * each body; `refuse` makes the next save answer with that 400 instead.
 */
function serveCardWithNote(startingCard: CardOut) {
  let card = startingCard
  const sent: SentNote[] = []
  const answers: { refuse: string | null } = { refuse: null }
  server.use(
    listHandler(() =>
      briefList([briefItem({ id: "b_1", topic: TOPIC, card })])
    ),
    http.put("*/briefs/:id/note", async ({ request }) => {
      const body: unknown = await request.json()
      if (!isSentNote(body))
        return HttpResponse.json({ error: "bad body" }, { status: 400 })
      sent.push(body)
      if (answers.refuse !== null)
        return HttpResponse.json({ error: answers.refuse }, { status: 400 })
      const text = body.text.trim()
      card = {
        ...card,
        note: text === "" ? null : text,
        note_addressed: text === "" ? false : body.addressed,
      }
      return HttpResponse.json(card)
    })
  )
  /** A note saved elsewhere (another tab): the next list the server serves carries it. */
  function noteSavedElsewhere(note: string) {
    card = { ...card, note, note_addressed: false }
  }
  return { sent, answers, noteSavedElsewhere }
}

async function openPanel() {
  const user = userEvent.setup()
  await user.click(
    await screen.findByRole("button", { name: new RegExp(TOPIC) })
  )
  const panel = await screen.findByRole("dialog", { name: TOPIC })
  return { user, panel }
}

/** The card on the board behind the open panel (hidden from the accessibility tree meanwhile). */
function boardCard() {
  return screen.getByRole("article", { name: new RegExp(TOPIC), hidden: true })
}

function noteBox(panel: HTMLElement) {
  return within(panel).getByRole("textbox", { name: "Your note" })
}

function addressedTick(panel: HTMLElement) {
  return within(panel).getByRole("checkbox", { name: "Addressed" })
}

afterEach(() => {
  server.events.removeAllListeners()
})

describe("the note in a card's panel", () => {
  it("saves what the owner types, and the card then shows it has a note", async () => {
    const { sent } = serveCardWithNote(couldntFinishCard(REASONS.WENT_WRONG))
    renderWithQuery(<BoardPage />)
    const { user, panel } = await openPanel()

    expect(addressedTick(panel)).toHaveProperty("disabled", true)
    await user.type(noteBox(panel), "  The sources look thin  ")
    await user.click(within(panel).getByRole("button", { name: "Save note" }))

    await waitFor(() =>
      expect(sent).toEqual([
        { text: "  The sources look thin  ", addressed: false },
      ])
    )
    await waitFor(() =>
      expect(noteBox(panel)).toHaveProperty("value", "The sources look thin")
    )
    expect(within(panel).getByText("Saved")).toBeTruthy()
    expect(addressedTick(panel)).toHaveProperty("disabled", false)
    const card = boardCard()
    expect(within(card).getByText("Your note")).toBeTruthy()
  })

  it("ticks Addressed straight away, greying the note, and unticks it", async () => {
    const { sent } = serveCardWithNote(
      withOwnerNote(couldntFinishCard(REASONS.WENT_WRONG), "Check the sources")
    )
    renderWithQuery(<BoardPage />)
    const { user, panel } = await openPanel()

    await user.click(addressedTick(panel))

    await waitFor(() =>
      expect(sent).toEqual([{ text: "Check the sources", addressed: true }])
    )
    await waitFor(() =>
      expect(addressedTick(panel)).toHaveProperty("checked", true)
    )
    expect(noteBox(panel).dataset.addressed).toBe("true")
    const card = boardCard()
    expect(within(card).getByText("Your note, addressed")).toBeTruthy()

    await user.click(addressedTick(panel))
    await waitFor(() =>
      expect(sent.at(-1)).toEqual({
        text: "Check the sources",
        addressed: false,
      })
    )
    await waitFor(() =>
      expect(addressedTick(panel)).toHaveProperty("checked", false)
    )
    expect(noteBox(panel).dataset.addressed).toBe("false")
  })

  it("saves unsaved typing together with the tick, so the new words aren't lost", async () => {
    const { sent } = serveCardWithNote(
      withOwnerNote(couldntFinishCard(REASONS.WENT_WRONG), "Check the sources")
    )
    renderWithQuery(<BoardPage />)
    const { user, panel } = await openPanel()

    await user.type(noteBox(panel), " again")
    await user.click(addressedTick(panel))

    await waitFor(() =>
      expect(sent).toEqual([
        { text: "Check the sources again", addressed: true },
      ])
    )
    await waitFor(() =>
      expect(addressedTick(panel)).toHaveProperty("checked", true)
    )
    expect(noteBox(panel)).toHaveProperty("value", "Check the sources again")

    // Unticking with more typing saves that typing too.
    await user.type(noteBox(panel), " twice")
    await user.click(addressedTick(panel))
    await waitFor(() =>
      expect(sent.at(-1)).toEqual({
        text: "Check the sources again twice",
        addressed: false,
      })
    )
  })

  it("saves a rewritten note as not addressed, and an unchanged one keeps its tick", async () => {
    const { sent } = serveCardWithNote(
      withOwnerNote(
        couldntFinishCard(REASONS.WENT_WRONG),
        "Check the sources",
        true
      )
    )
    renderWithQuery(<BoardPage />)
    const { user, panel } = await openPanel()

    await user.click(within(panel).getByRole("button", { name: "Save note" }))
    await waitFor(() =>
      expect(sent).toEqual([{ text: "Check the sources", addressed: true }])
    )

    await user.type(noteBox(panel), " and the title")
    await user.click(within(panel).getByRole("button", { name: "Save note" }))
    await waitFor(() =>
      expect(sent.at(-1)).toEqual({
        text: "Check the sources and the title",
        addressed: false,
      })
    )
    await waitFor(() =>
      expect(addressedTick(panel)).toHaveProperty("checked", false)
    )
  })

  it("saves unsaved typing when the panel closes, as not addressed", async () => {
    const { sent } = serveCardWithNote(
      withOwnerNote(
        couldntFinishCard(REASONS.WENT_WRONG),
        "Check the sources",
        true
      )
    )
    renderWithQuery(<BoardPage />)
    const { user, panel } = await openPanel()

    await user.type(noteBox(panel), " and the title")
    await user.keyboard("{Escape}")

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
    await waitFor(() =>
      expect(sent).toEqual([
        { text: "Check the sources and the title", addressed: false },
      ])
    )
    await waitFor(() =>
      expect(within(boardCard()).getByText("Your note")).toBeTruthy()
    )
  })

  it("sends nothing when the panel closes with no unsaved typing", async () => {
    const { sent } = serveCardWithNote(
      withOwnerNote(couldntFinishCard(REASONS.WENT_WRONG), "Check the sources")
    )
    renderWithQuery(<BoardPage />)
    const { user } = await openPanel()

    await user.keyboard("{Escape}")

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
    expect(sent).toEqual([])
  })

  it("never deletes a saved note because the box was emptied and the panel closed", async () => {
    const { sent } = serveCardWithNote(
      withOwnerNote(couldntFinishCard(REASONS.WENT_WRONG), "Check the sources")
    )
    renderWithQuery(<BoardPage />)
    const { user, panel } = await openPanel()

    await user.clear(noteBox(panel))
    await user.keyboard("{Escape}")

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
    expect(sent).toEqual([])
    expect(within(boardCard()).getByText("Your note")).toBeTruthy()
  })

  it("can't take more characters than the server keeps", async () => {
    serveCardWithNote(couldntFinishCard(REASONS.WENT_WRONG))
    renderWithQuery(<BoardPage />)
    const { panel } = await openPanel()

    expect(noteBox(panel).getAttribute("maxlength")).toBe("5000")
  })

  it("asks before the page is left with unsaved typing (e.g. Publish going to Google sign-in)", async () => {
    serveCardWithNote(couldntFinishCard(REASONS.WENT_WRONG))
    renderWithQuery(<BoardPage />)
    const { user, panel } = await openPanel()

    const leavingWithNothingTyped = new Event("beforeunload", {
      cancelable: true,
    })
    window.dispatchEvent(leavingWithNothingTyped)
    expect(leavingWithNothingTyped.defaultPrevented).toBe(false)

    await user.type(noteBox(panel), "Fix the ending")
    const leavingWithTyping = new Event("beforeunload", { cancelable: true })
    window.dispatchEvent(leavingWithTyping)
    expect(leavingWithTyping.defaultPrevented).toBe(true)
  })

  it("closes quietly when the save on closing gets no answer", async () => {
    serveCardWithNote(couldntFinishCard(REASONS.WENT_WRONG))
    const tried: string[] = []
    server.use(
      http.put("*/briefs/:id/note", () => {
        tried.push("put")
        return HttpResponse.error()
      })
    )
    renderWithQuery(<BoardPage />)
    const { user, panel } = await openPanel()

    await user.type(noteBox(panel), "Anything")
    await user.keyboard("{Escape}")

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
    await waitFor(() => expect(tried).toEqual(["put"]))
    expect(within(boardCard()).queryByText(/^Note/)).toBeNull()
  })

  it("keeps unsaved typing when the board refreshes, and follows the server when there is none", async () => {
    const { noteSavedElsewhere } = serveCardWithNote(
      couldntFinishCard(REASONS.WENT_WRONG)
    )
    const { queryClient } = renderWithQuery(<BoardPage />)
    const { user, panel } = await openPanel()
    /** The board reads the list again, as its poll or a focus would. */
    const refreshedWithNote = async (note: string) => {
      noteSavedElsewhere(note)
      await act(() => refreshBoard(queryClient))
    }

    // No unsaved edits: a note saved elsewhere (another tab) shows up.
    await refreshedWithNote("Written in another tab")
    await waitFor(() =>
      expect(noteBox(panel)).toHaveProperty("value", "Written in another tab")
    )

    // Typing: a refresh doesn't wipe it.
    await user.clear(noteBox(panel))
    await user.type(noteBox(panel), "Half a thought")
    await refreshedWithNote("Changed again elsewhere")
    await waitFor(() =>
      expect(
        queryClient.getQueryData<BriefListOut>(boardQueryKey)?.items[0]?.card
          .note
      ).toBe("Changed again elsewhere")
    )
    expect(noteBox(panel)).toHaveProperty("value", "Half a thought")
  })

  it("shows the API's reason when a save is refused, and keeps the text", async () => {
    const { answers } = serveCardWithNote(couldntFinishCard(REASONS.WENT_WRONG))
    answers.refuse = "note must be at most 5000 characters"
    renderWithQuery(<BoardPage />)
    const { user, panel } = await openPanel()

    await user.type(noteBox(panel), "Too long")
    await user.click(within(panel).getByRole("button", { name: "Save note" }))

    expect(
      await within(panel).findByText("note must be at most 5000 characters")
    ).toBeTruthy()
    expect(noteBox(panel)).toHaveProperty("value", "Too long")
  })

  it("says Simone couldn't be reached when the save gets no answer", async () => {
    serveCardWithNote(couldntFinishCard(REASONS.WENT_WRONG))
    server.use(http.put("*/briefs/:id/note", () => HttpResponse.error()))
    renderWithQuery(<BoardPage />)
    const { user, panel } = await openPanel()

    await user.type(noteBox(panel), "Anything")
    await user.click(within(panel).getByRole("button", { name: "Save note" }))

    expect(
      await within(panel).findByText("Couldn't reach Simone, try again")
    ).toBeTruthy()
  })

  it("clears the note when it is saved empty", async () => {
    serveCardWithNote(
      withOwnerNote(couldntFinishCard(REASONS.WENT_WRONG), "Old note")
    )
    renderWithQuery(<BoardPage />)
    const { user, panel } = await openPanel()

    await user.clear(noteBox(panel))
    await user.click(within(panel).getByRole("button", { name: "Save note" }))

    const card = boardCard()
    await waitFor(() => expect(within(card).queryByText(/^Note/)).toBeNull())
    expect(addressedTick(panel)).toHaveProperty("disabled", true)
  })
})
