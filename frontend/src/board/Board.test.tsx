import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"

import type { BriefListOut } from "@/api/generated"
import { listDownHandler, listHandler, rawListHandler } from "@/mocks/handlers"
import {
  REASONS,
  briefItem,
  briefList,
  couldntFinishCard,
  failedChecksCard,
  readyCard,
  runningCard,
} from "@/mocks/fixtures"
import { renderWithQuery } from "@/test/renderBoard"
import { server } from "@/test/server"

import { Board } from "./Board"
import {
  BOARD_LIMIT,
  BOARD_POLL_MS,
  boardQueryOptions,
  activeQueryOptions,
} from "./boardQuery"

function minutesAgo(minutes: number): Date {
  return new Date(Date.now() - minutes * 60_000)
}

function serve(list: BriefListOut) {
  server.use(listHandler(list))
}

async function column(name: "Researching" | "Brief ready") {
  return screen.findByRole("region", { name })
}

function card(region: HTMLElement, topic: string) {
  return within(region).getByRole("article", { name: new RegExp(topic) })
}

const everyState = briefList([
  briefItem({
    id: "b_5",
    topic: "Octopus brains",
    card: runningCard(3),
    createdAt: minutesAgo(3),
  }),
  briefItem({
    id: "b_4",
    topic: "El nino",
    card: failedChecksCard(REASONS.RETIRED, 9),
  }),
  briefItem({
    id: "b_3",
    topic: "Lost cities",
    card: couldntFinishCard(REASONS.NOT_ENOUGH_SOURCES),
  }),
  briefItem({ id: "b_2", topic: "Honey bees", card: readyCard(14) }),
])

describe("Board", () => {
  it("puts every state in its column with its colour, icon and badge", async () => {
    serve(everyState)
    renderWithQuery(<Board />)

    const researching = await column("Researching")
    const briefReady = await column("Brief ready")
    await within(researching).findByText("Octopus brains")

    const running = card(researching, "Octopus brains")
    expect(running.dataset.tone).toBe("orange")
    expect(within(running).getByTestId("icon-spinner")).toBeTruthy()
    expect(
      within(running).getByText("Step 3 of 8: Extracting claims")
    ).toBeTruthy()
    expect(within(running).getByText("Started 3 min ago")).toBeTruthy()

    const failed = card(researching, "El nino")
    expect(failed.dataset.tone).toBe("red")
    expect(within(failed).getByTestId("icon-cross")).toBeTruthy()
    expect(within(failed).getByText("Failed checks")).toBeTruthy()
    expect(within(failed).getByText(REASONS.RETIRED)).toBeTruthy()
    expect(within(failed).getByText("9 facts")).toBeTruthy()

    const couldnt = card(researching, "Lost cities")
    expect(couldnt.dataset.tone).toBe("grey")
    expect(within(couldnt).getByTestId("icon-warning")).toBeTruthy()
    expect(within(couldnt).getByText("Couldn't finish")).toBeTruthy()
    expect(within(couldnt).getByText(REASONS.NOT_ENOUGH_SOURCES)).toBeTruthy()

    const ready = card(briefReady, "Honey bees")
    expect(ready.dataset.tone).toBe("green")
    expect(within(ready).getByTestId("icon-check")).toBeTruthy()
    expect(within(ready).getByText("Verified")).toBeTruthy()
    expect(within(ready).getByText("14 facts")).toBeTruthy()

    expect(within(briefReady).queryByText("Octopus brains")).toBeNull()
    expect(within(researching).queryByText("Honey bees")).toBeNull()
  })

  it("shows Waiting to start for a running card with no step yet", async () => {
    serve(
      briefList([
        briefItem({ id: "b_1", topic: "Tides", card: runningCard(null) }),
      ])
    )
    renderWithQuery(<Board />)

    const researching = await column("Researching")
    const tides = await within(researching).findByRole("article", {
      name: /Tides/,
    })
    expect(within(tides).getByText("Waiting to start")).toBeTruthy()
    expect(tides.dataset.tone).toBe("orange")
  })

  it("shows a state it doesn't know as a grey Unknown status card in Researching", async () => {
    server.use(
      rawListHandler({
        items: [
          {
            ...briefItem({
              id: "b_1",
              topic: "Whale song",
              card: readyCard(10),
            }),
            card: {
              column: "brief_ready",
              state: "scripting",
              step: null,
              reason: null,
              fact_count: 10,
            },
          },
        ],
        next_cursor: null,
      })
    )
    renderWithQuery(<Board />)

    const researching = await column("Researching")
    const whale = await within(researching).findByRole("article", {
      name: /Whale song/,
    })
    expect(whale.dataset.tone).toBe("grey")
    expect(within(whale).getByTestId("icon-question")).toBeTruthy()
    expect(within(whale).getByText("Unknown status")).toBeTruthy()
    expect(
      within(await column("Brief ready")).queryByText("Whale song")
    ).toBeNull()
  })

  it("puts a card with an unknown column in Researching", async () => {
    server.use(
      rawListHandler({
        items: [
          {
            ...briefItem({
              id: "b_1",
              topic: "Coral reefs",
              card: couldntFinishCard(REASONS.SHOWN_INTERRUPTED),
            }),
            card: {
              column: "scriptwriting",
              state: "couldnt_finish",
              step: null,
              reason: REASONS.SHOWN_INTERRUPTED,
              fact_count: null,
            },
          },
        ],
        next_cursor: null,
      })
    )
    renderWithQuery(<Board />)

    const researching = await column("Researching")
    const coral = await within(researching).findByRole("article", {
      name: /Coral reefs/,
    })
    expect(within(coral).getByText("Couldn't finish")).toBeTruthy()
  })

  it("filters Researching by state, and shows unknown cards only under All", async () => {
    server.use(
      rawListHandler({
        items: [
          ...everyState.items,
          {
            ...briefItem({
              id: "b_1",
              topic: "Whale song",
              card: readyCard(10),
            }),
            card: {
              column: "researching",
              state: "scripting",
              step: null,
              reason: null,
              fact_count: null,
            },
          },
        ],
        next_cursor: null,
      })
    )
    const user = userEvent.setup()
    renderWithQuery(<Board />)

    const researching = await column("Researching")
    await within(researching).findByText("Octopus brains")
    const visible = () =>
      within(researching)
        .queryAllByRole("article")
        .map((article) => article.getAttribute("aria-label"))

    expect(visible()).toHaveLength(4)

    await user.click(screen.getByRole("button", { name: "Running" }))
    expect(visible()).toEqual([expect.stringMatching(/Octopus brains/)])

    await user.click(screen.getByRole("button", { name: "Failed checks" }))
    expect(visible()).toEqual([expect.stringMatching(/El nino/)])

    await user.click(screen.getByRole("button", { name: "Couldn't finish" }))
    expect(visible()).toEqual([expect.stringMatching(/Lost cities/)])

    await user.click(screen.getByRole("button", { name: "All" }))
    expect(visible()).toHaveLength(4)

    // The filter never touches Brief ready.
    await user.click(screen.getByRole("button", { name: "Running" }))
    expect(
      within(await column("Brief ready")).getByText("Honey bees")
    ).toBeTruthy()
  })

  it("says when the Researching filter matches nothing, and offers to show all", async () => {
    serve(
      briefList([
        briefItem({ id: "b_2", topic: "Octopus brains", card: runningCard(3) }),
        briefItem({ id: "b_1", topic: "Honey bees", card: readyCard(14) }),
      ])
    )
    const user = userEvent.setup()
    renderWithQuery(<Board />)
    const researching = await column("Researching")
    await within(researching).findByText("Octopus brains")
    expect(within(researching).queryByText(/No topics match/)).toBeNull()

    await user.click(screen.getByRole("button", { name: "Failed checks" }))
    expect(
      within(researching).getByText("No topics match “Failed checks”")
    ).toBeTruthy()
    expect(within(researching).queryByText("No topics yet")).toBeNull()

    await user.click(
      within(researching).getByRole("button", { name: "Show all" })
    )
    expect(within(researching).getByText("Octopus brains")).toBeTruthy()
    expect(
      screen.getByRole("button", { name: "All" }).getAttribute("aria-pressed")
    ).toBe("true")
  })

  it("explains empty columns", async () => {
    serve(briefList([]))
    renderWithQuery(<Board />)

    expect(
      await within(await column("Researching")).findByText("No topics yet")
    ).toBeTruthy()
    expect(
      within(await column("Brief ready")).getByText(
        "Briefs that pass their checks appear here"
      )
    ).toBeTruthy()
  })

  it("says it shows the latest 100 only when there are more", async () => {
    serve(briefList(everyState.items, "b_1"))
    const { unmount } = renderWithQuery(<Board />)
    expect(
      await screen.findByText("Showing the latest 100 topics")
    ).toBeTruthy()
    unmount()

    serve(briefList(everyState.items, null))
    renderWithQuery(<Board />)
    await within(await column("Researching")).findByText("Octopus brains")
    expect(screen.queryByText("Showing the latest 100 topics")).toBeNull()
  })

  it("says it couldn't reach Simone when the first load fails", async () => {
    server.use(listDownHandler())
    renderWithQuery(<Board />)

    expect(
      await screen.findByText("Couldn't reach Simone", {}, { timeout: 4000 })
    ).toBeTruthy()
    expect(screen.getByText(/keeps retrying on its own/)).toBeTruthy()
  })

  it(
    "updates a card live on the next poll",
    async () => {
      let step = 1
      server.use(
        listHandler(() =>
          briefList([
            briefItem({ id: "b_1", topic: "Tides", card: runningCard(step) }),
          ])
        )
      )
      renderWithQuery(<Board />)

      const researching = await column("Researching")
      expect(
        await within(researching).findByText("Step 1 of 8: Planning")
      ).toBeTruthy()

      step = 2
      expect(
        await within(researching).findByText(
          "Step 2 of 8: Searching sources",
          {},
          { timeout: BOARD_POLL_MS + 2000 }
        )
      ).toBeTruthy()
    },
    BOARD_POLL_MS + 5000
  )

  it("asks for the newest 100 api topics", async () => {
    const requested: URL[] = []
    server.use(listHandler(() => briefList([])))
    server.events.on("request:start", ({ request }) => {
      requested.push(new URL(request.url))
    })
    renderWithQuery(<Board />)

    await waitFor(() => expect(requested.length).toBeGreaterThan(0))
    expect(requested[0]?.searchParams.get("limit")).toBe(String(BOARD_LIMIT))
    expect(requested[0]?.searchParams.has("origin")).toBe(false) // the API defaults to api
    server.events.removeAllListeners()
  })
})

describe("the board's queries", () => {
  it("fetches the full list, polling only while broken, retrying once at once", () => {
    const options = boardQueryOptions()
    // A function: every 3 s after a failed fetch, never otherwise (see polling.test.tsx).
    expect(typeof options.refetchInterval).toBe("function")
    expect(options.retry).toBe(1)
    expect(options.retryDelay).toBe(0)
  })

  it("polls the active list every 3 seconds, retries once at once, and only while the tab is visible", () => {
    const options = activeQueryOptions(true)
    expect(options.refetchInterval).toBe(3000)
    expect(options.retry).toBe(1)
    expect(options.retryDelay).toBe(0)
    expect(options.refetchIntervalInBackground).toBeUndefined()
    expect(activeQueryOptions(false).enabled).toBe(false)
  })
})

describe("each column's card list", () => {
  it("is a labelled group the keyboard can reach, so it can be scrolled", async () => {
    serve(everyState)
    renderWithQuery(<Board />)

    const researching = await column("Researching")
    const cards = within(researching).getByRole("group", {
      name: "Researching cards",
    })
    expect(cards.tabIndex).toBe(0)
    expect(
      within(cards).getByRole("article", { name: /Octopus brains/ })
    ).toBeTruthy()
    const briefReady = await column("Brief ready")
    expect(
      within(briefReady).getByRole("group", { name: "Brief ready cards" })
    ).toBeTruthy()
  })
})
