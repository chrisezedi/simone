import { act, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { focusManager } from "@tanstack/react-query"
import { afterEach, describe, expect, it } from "vitest"

import type { BriefListOut } from "@/api/generated"
import { briefHandler, listHandler } from "@/mocks/handlers"
import {
  REASONS,
  briefDetail,
  briefItem,
  briefList,
  failedChecksCard,
  octopusBrief,
  readyCard,
  runningCard,
} from "@/mocks/fixtures"
import { renderWithQuery } from "@/test/renderBoard"
import { server } from "@/test/server"

import { BOARD_POLL_MS } from "./boardQuery"
import { BoardPage } from "./BoardPage"

// Local-time dates, so the expected text doesn't depend on the machine's time zone.
const started = new Date(2026, 10, 29, 14, 32)
const finished = new Date(2026, 10, 29, 14, 36)

function minutesAgo(minutes: number): Date {
  return new Date(Date.now() - minutes * 60_000)
}

async function openPanel(topic: string) {
  const user = userEvent.setup()
  const researching = await screen.findByRole("region", {
    name: "Researching",
  })
  const briefReady = screen.getByRole("region", { name: "Brief ready" })
  const issues = screen.getByRole("region", { name: "Issues" })
  const card =
    within(researching).queryByRole("button", { name: new RegExp(topic) }) ??
    within(issues).queryByRole("button", { name: new RegExp(topic) }) ??
    within(briefReady).getByRole("button", { name: new RegExp(topic) })
  await user.click(card)
  return { user, panel: await screen.findByRole("dialog") }
}

/** Serves the list, and a brief for each of its items (a ready card's panel asks for one). */
function serve(list: BriefListOut | (() => BriefListOut)) {
  const current = () => (typeof list === "function" ? list() : list)
  server.use(
    listHandler(list),
    briefHandler((id) => {
      const item = current().items.find((candidate) => candidate.id === id)
      return item === undefined
        ? undefined
        : briefDetail(item, octopusBrief(item.topic).brief)
    }).handler
  )
}

describe("the summary panel", () => {
  afterEach(() => {
    focusManager.setFocused(undefined)
  })

  it("shows a finished card's state, times, how long it took and its facts", async () => {
    serve(
      briefList([
        briefItem({
          id: "b_1",
          topic: "Honey bees",
          card: readyCard(14),
          createdAt: started,
          finishedAt: finished,
        }),
      ])
    )
    renderWithQuery(<BoardPage />)
    await screen.findByText("Honey bees")
    const { panel } = await openPanel("Honey bees")

    expect(screen.getByRole("dialog", { name: "Honey bees" })).toBe(panel)
    expect(within(panel).getByText("Ready")).toBeTruthy()
    expect(within(panel).getByText("Started 29 Nov, 14:32")).toBeTruthy()
    expect(
      within(panel).getByText("Finished 29 Nov, 14:36 (took 4 min)")
    ).toBeTruthy()
    expect(within(panel).getByText("14")).toBeTruthy()
  })

  it("shows the reason a card failed", async () => {
    serve(
      briefList([
        briefItem({
          id: "b_1",
          topic: "El nino",
          card: failedChecksCard(REASONS.RETIRED, 9),
          createdAt: started,
          finishedAt: finished,
        }),
      ])
    )
    renderWithQuery(<BoardPage />)
    await screen.findByText("El nino")
    const { panel } = await openPanel("El nino")
    expect(within(panel).getByText("Failed checks")).toBeTruthy()
    expect(within(panel).getByText(REASONS.RETIRED)).toBeTruthy()
  })

  it("lists the facts that didn't pass on a card that failed its checks, with the judges' reasons", async () => {
    const item = briefItem({
      id: "b_1",
      topic: "Stamford Bridge",
      card: failedChecksCard(REASONS.FACTS_FAILED, null),
      createdAt: started,
      finishedAt: finished,
    })
    server.use(
      listHandler(briefList([item])),
      briefHandler(() => ({
        ...briefDetail(item, null, [
          {
            id: "c9",
            fact: "The ground opened in 1905.",
            quotes: [],
            removed_by: "Accuracy check",
            reason: "Sources say 1877.",
            sources: [],
          },
        ]),
        fact_check_counts: {
          checked: 8,
          passed: 6,
          unsure: 1,
          removed: 1,
          needed: 8,
        },
        unsure_facts: [
          {
            id: "c3",
            fact: "The bridge was named after a creek.",
            reason: "Only one source mentions it.",
          },
        ],
      })).handler
    )
    renderWithQuery(<BoardPage />)
    await screen.findByText("Stamford Bridge")
    const { panel } = await openPanel("Stamford Bridge")

    expect(
      await within(panel).findByText(
        "8 facts checked: 6 passed, 1 unsure, 1 removed. 8 must pass."
      )
    ).toBeTruthy()
    const unsure = await within(panel).findByRole("list", {
      name: "Facts the checkers were unsure about",
    })
    expect(
      within(unsure).getByText("The bridge was named after a creek.")
    ).toBeTruthy()
    expect(
      within(unsure).getByText("Only one source mentions it.")
    ).toBeTruthy()
    const removed = within(panel).getByRole("list", { name: "Removed facts" })
    expect(within(removed).getByText("The ground opened in 1905.")).toBeTruthy()
    expect(within(removed).getByText("Sources say 1877.")).toBeTruthy()
  })

  it("shows the current step and Started N min ago while running, with no finished time and no facts yet", async () => {
    serve(
      briefList([
        briefItem({
          id: "b_1",
          topic: "Octopus brains",
          card: runningCard(3),
          createdAt: minutesAgo(3),
        }),
      ])
    )
    renderWithQuery(<BoardPage />)
    await screen.findByText("Octopus brains")
    const { panel } = await openPanel("Octopus brains")

    expect(
      within(panel).getByText("Step 3 of 10: Extracting claims")
    ).toBeTruthy()
    expect(within(panel).getByText("Started 3 min ago")).toBeTruthy()
    expect(within(panel).queryByText(/^Finished/)).toBeNull()
    expect(within(panel).getByText("–")).toBeTruthy()
  })

  it("shows no finished time when the API has none, and never uses updated_at instead", async () => {
    serve(
      briefList([
        {
          ...briefItem({
            id: "b_1",
            topic: "El nino",
            card: failedChecksCard(REASONS.RETIRED, 9),
            createdAt: started,
            finishedAt: null,
          }),
          updated_at: finished.toISOString(),
        },
      ])
    )
    renderWithQuery(<BoardPage />)
    await screen.findByText("El nino")
    const { panel } = await openPanel("El nino")

    expect(within(panel).getByText("Started 29 Nov, 14:32")).toBeTruthy()
    expect(within(panel).queryByText(/Finished|took|14:36/)).toBeNull()
  })

  it(
    "follows the card live, and says when it is no longer on the board",
    async () => {
      const state: { step: number | "done" | "gone" } = { step: 1 }
      serve(() => {
        if (state.step === "gone") return briefList([])
        return briefList([
          briefItem({
            id: "b_1",
            topic: "Tides",
            card:
              state.step === "done" ? readyCard(12) : runningCard(state.step),
            createdAt: started,
            finishedAt: state.step === "done" ? finished : null,
          }),
        ])
      })
      renderWithQuery(<BoardPage />)
      await screen.findByText("Tides")
      const { panel } = await openPanel("Tides")
      const poll = { timeout: BOARD_POLL_MS + 2000 }

      expect(within(panel).getByText("Step 1 of 10: Planning")).toBeTruthy()

      state.step = "done"
      expect(await within(panel).findByText("Ready", {}, poll)).toBeTruthy()
      expect(
        within(panel).getByText("Finished 29 Nov, 14:36 (took 4 min)")
      ).toBeTruthy()
      expect(within(panel).getByText("12")).toBeTruthy()

      // Nothing runs now, so nothing polls: the list is next fetched when the window regains focus.
      state.step = "gone"
      act(() => {
        focusManager.setFocused(false)
        focusManager.setFocused(true)
      })
      expect(
        await within(panel).findByText(
          "This topic is no longer on the board",
          {},
          poll
        )
      ).toBeTruthy()
    },
    2 * BOARD_POLL_MS + 6000
  )

  it("closes with Esc and with ✕", async () => {
    serve(
      briefList([briefItem({ id: "b_1", topic: "Tides", card: readyCard(3) })])
    )
    renderWithQuery(<BoardPage />)
    await screen.findByText("Tides")

    const first = await openPanel("Tides")
    await first.user.keyboard("{Escape}")
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())

    const second = await openPanel("Tides")
    await second.user.click(
      within(second.panel).getByRole("button", { name: "Close" })
    )
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
  })

  it("opens from the keyboard: Tab to a card, Enter", async () => {
    serve(
      briefList([briefItem({ id: "b_1", topic: "Tides", card: readyCard(3) })])
    )
    renderWithQuery(<BoardPage />)
    await screen.findByText("Tides")
    const user = userEvent.setup()

    const card = screen.getByRole("button", { name: /Tides/ })
    for (
      let presses = 0;
      presses < 20 && document.activeElement !== card;
      presses++
    )
      await user.tab()
    expect(document.activeElement).toBe(card)
    await user.keyboard("{Enter}")
    expect(await screen.findByRole("dialog", { name: "Tides" })).toBeTruthy()
  })
})
