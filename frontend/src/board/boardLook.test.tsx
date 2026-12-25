import { fireEvent, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"

import type { CardOut } from "@/api/generated"
import { listHandler } from "@/mocks/handlers"
import {
  briefItem,
  briefList,
  movedToIssues,
  ownerQuestion,
  readyCard,
  runningCard,
  scriptReadyCard,
  simonesAngle,
  videoReadyCard,
} from "@/mocks/fixtures"
import { renderWithQuery } from "@/test/renderBoard"
import { server } from "@/test/server"

import { Board } from "./Board"
import { BoardPage } from "./BoardPage"

function serveCards(cards: Record<string, CardOut>) {
  server.use(
    listHandler(
      briefList(
        Object.entries(cards).map(([topic, card], index) =>
          briefItem({ id: `b_${index + 1}`, topic, card })
        )
      )
    )
  )
}

function cardOf(topic: string) {
  return screen.findByRole("article", { name: new RegExp(topic) })
}

function region(name: string) {
  return screen.findByRole("region", { name })
}

describe("a finished video's picture", () => {
  it("shows on its card, in Issues too, and not on a card without a video", async () => {
    serveCards({
      Tides: videoReadyCard(12),
      Bridges: movedToIssues(videoReadyCard(9)),
      Bees: scriptReadyCard(9),
      Gone: videoReadyCard(9, "video_missing"),
    })
    renderWithQuery(<Board />)

    const picture = (await cardOf("Tides")).querySelector("img")
    expect(picture?.getAttribute("src")).toMatch(/\/briefs\/b_1\/video\/cover$/)
    expect(picture?.getAttribute("alt")).toBe("")
    expect((await cardOf("Bridges")).querySelector("img")).not.toBeNull()
    expect((await cardOf("Bees")).querySelector("img")).toBeNull()
    expect((await cardOf("Gone")).querySelector("img")).toBeNull()
  })

  it("leaves no broken picture when there is none", async () => {
    serveCards({ Tides: videoReadyCard(12) })
    renderWithQuery(<Board />)

    const card = await cardOf("Tides")
    const picture = card.querySelector("img")
    if (picture === null)
      throw new Error("the card should start with a picture")
    fireEvent.error(picture)
    expect(card.querySelector("img")).toBeNull()
  })
})

describe("empty stages", () => {
  it("fold to a strip with their name and count, and open and close from their name", async () => {
    serveCards({ Tides: readyCard(12) })
    const user = userEvent.setup()
    renderWithQuery(<Board />)

    const published = await region("Published")
    expect(within(published).getByText("0")).toBeTruthy()
    expect(
      within(published).queryByText("Posted videos appear here")
    ).toBeNull()

    const name = within(published).getByRole("button", { name: "Published" })
    expect(name.getAttribute("aria-expanded")).toBe("false")
    await user.click(name)
    expect(
      within(published).getByText("Posted videos appear here")
    ).toBeTruthy()
    expect(name.getAttribute("aria-expanded")).toBe("true")

    name.focus()
    await user.keyboard("{Enter}")
    expect(
      within(published).queryByText("Posted videos appear here")
    ).toBeNull()
  })

  it("stay open when the whole board is empty, to explain it", async () => {
    server.use(listHandler(briefList([])))
    renderWithQuery(<Board />)
    expect(
      within(await region("Published")).getByText("Posted videos appear here")
    ).toBeTruthy()
  })

  it("can't fold a stage that holds cards", async () => {
    serveCards({ Tides: readyCard(12) })
    renderWithQuery(<Board />)
    const briefReady = await region("Brief ready")
    expect(
      within(briefReady).queryByRole("button", { name: "Brief ready" })
    ).toBeNull()
  })
})

describe("what a card says", () => {
  it("hides a question that only repeats the topic, and shows one that differs", async () => {
    serveCards({
      "How dams work": videoReadyCard(
        12,
        "video_ready",
        ownerQuestion("how dams work ")
      ),
      Pyramids: runningCard(3, simonesAngle("Why does Sudan have more?")),
    })
    renderWithQuery(<Board />)

    const dams = await cardOf("How dams work")
    expect(within(dams).getAllByText(/how dams work/i)).toHaveLength(1)
    expect(
      within(await cardOf("Pyramids")).getByText("Why does Sudan have more?")
    ).toBeTruthy()
  })

  it("says its state in Issues, and not where the column already says it", async () => {
    serveCards({
      Tides: videoReadyCard(12),
      Bridges: movedToIssues(videoReadyCard(9)),
    })
    renderWithQuery(<Board />)
    expect(within(await cardOf("Tides")).queryByText("Video ready")).toBeNull()
    expect(
      within(await cardOf("Bridges")).getByText("Video ready")
    ).toBeTruthy()
  })

  it("shows the total time; the panel splits it by stage", async () => {
    serveCards({
      Tides: {
        ...videoReadyCard(12),
        times: {
          research_seconds: 360,
          script_seconds: 50,
          video_seconds: 1680,
          total_seconds: 2090,
        },
      },
    })
    const user = userEvent.setup()
    renderWithQuery(<BoardPage />)

    const card = await cardOf("Tides")
    expect(within(card).getByText("35 min")).toBeTruthy()
    expect(within(card).queryByText(/Research 6 min/)).toBeNull()

    await user.click(within(card).getByRole("button", { name: /^Tides/ }))
    const panel = await screen.findByRole("dialog", { name: "Tides" })
    expect(
      within(panel).getByText("Research 6 min, Script 50 s, Video 28 min")
    ).toBeTruthy()
  })
})

describe("Ready to post", () => {
  it("marks Video ready while a video waits for the owner", async () => {
    serveCards({ Tides: videoReadyCard(12) })
    renderWithQuery(<Board />)
    expect(
      within(await region("Video ready")).getByText("Ready to post")
    ).toBeTruthy()
  })

  it("is not said of a video whose file is gone", async () => {
    serveCards({ Tides: videoReadyCard(12, "video_missing") })
    renderWithQuery(<Board />)
    expect(
      within(await region("Video ready")).queryByText("Ready to post")
    ).toBeNull()
  })
})

describe("Issues in a wide window", () => {
  function useAWideWindow() {
    const narrow = window.matchMedia
    vi.spyOn(window, "matchMedia").mockImplementation((query) =>
      Object.assign(narrow(query), { matches: true })
    )
  }
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it("shows two cards side by side, and one once five stages are open", async () => {
    useAWideWindow()
    serveCards({
      Tides: readyCard(12),
      Bees: scriptReadyCard(9),
      Dams: videoReadyCard(9),
      Bridges: movedToIssues(videoReadyCard(9)),
      Pisa: movedToIssues(readyCard(9)),
    })
    const user = userEvent.setup()
    renderWithQuery(<Board />)

    const issues = await region("Issues")
    expect(issues.dataset.wide).toBe("true")
    expect(within(issues).getAllByRole("article")).toHaveLength(2)

    // A stage opened by hand takes room too.
    await user.click(screen.getByRole("button", { name: "Published" }))
    expect(issues.dataset.wide).toBe("false")
    expect(within(issues).getAllByRole("article")).toHaveLength(2)
  })
})
