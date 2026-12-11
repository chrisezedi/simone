import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { http, HttpResponse } from "msw"
import { describe, expect, it } from "vitest"

import type { BriefDocOut, BriefOut, BriefSummaryOut } from "@/api/generated"
import { briefHandler, listHandler } from "@/mocks/handlers"
import {
  REASONS,
  briefDetail,
  briefItem,
  briefList,
  couldntFinishCard,
  octopusBrief,
  readyCard,
  runningCard,
} from "@/mocks/fixtures"
import { renderWithQuery } from "@/test/renderBoard"
import { server } from "@/test/server"

import { BoardPage } from "./BoardPage"

const ready = briefItem({
  id: "b_1",
  topic: "Why octopuses have three hearts",
  card: readyCard(3),
})

/** Serves the board with `items` and the brief behind each id from `briefs`. */
function serve(items: BriefSummaryOut[], briefs: Record<string, BriefOut>) {
  const brief = briefHandler((id) => briefs[id])
  server.use(listHandler(briefList(items)), brief.handler)
  return brief.requests
}

async function openCard(topic: string) {
  const user = userEvent.setup()
  await user.click(
    await screen.findByRole("button", { name: new RegExp(topic) })
  )
  return { user, panel: await screen.findByRole("dialog", { name: topic }) }
}

function octopus(): BriefOut {
  const { brief, removedFacts } = octopusBrief(ready.topic)
  return briefDetail(ready, brief, removedFacts)
}

describe("the panel of a ready brief", () => {
  it("fetches the brief once and shows it in order: summary, angle, key points, caveats, removed facts, facts", async () => {
    const requests = serve([ready], { b_1: octopus() })
    renderWithQuery(<BoardPage />)
    const { user, panel } = await openCard(ready.topic)

    // The top part stays.
    expect(within(panel).getByText("Ready")).toBeTruthy()
    expect(within(panel).getByText("3")).toBeTruthy() // the fact count

    expect(
      await within(panel).findByText(/^Octopuses have two hearts/)
    ).toBeTruthy()
    const headings = within(panel)
      .getAllByRole("heading", { level: 3 })
      .map((heading) => heading.textContent)
    expect(headings).toEqual([
      "Summary",
      "Angle",
      "Key points",
      "Caveats",
      "Removed facts",
      "Facts",
    ])
    expect(
      within(panel).getByText(/systemic heart stops while an octopus swims/)
    ).toBeTruthy()
    expect(
      within(panel).getByText(/Haemocyanin, a copper protein/)
    ).toBeTruthy()

    // Each fact with its quote and its source as a safe link.
    const facts = within(panel).getByRole("list", { name: "Facts" })
    // Only the facts themselves, not the source lists inside them.
    const items = within(facts)
      .getAllByRole("listitem")
      .filter((item) => item.parentElement === facts)
    expect(items).toHaveLength(3)
    const first = items[0]
    if (first === undefined) throw new Error("no first fact")
    expect(within(first).getByText(/^An octopus has three hearts/)).toBeTruthy()
    expect(
      within(first).getByText(/Two of the hearts work exclusively/)
    ).toBeTruthy()
    const link = within(first).getByRole("link", {
      name: /Why do octopuses have three hearts\?/,
    })
    expect(link.getAttribute("href")).toBe(
      "https://ocean.si.edu/ocean-life/invertebrates/octopuses-three-hearts"
    )
    expect(link.getAttribute("target")).toBe("_blank")
    expect(link.getAttribute("rel")).toBe("noopener noreferrer")
    expect(within(first).getByText("Smithsonian Ocean")).toBeTruthy()
    expect(within(first).queryByText("Unsure")).toBeNull()

    // The unsure fact says so, with the judges' reason.
    const unsure = items[2]
    if (unsure === undefined) throw new Error("no third fact")
    expect(within(unsure).getByText("Unsure")).toBeTruthy()
    expect(within(unsure).getByText(/doesn't say for how long/)).toBeTruthy()

    expect(within(panel).getByText(/Most studies cover/)).toBeTruthy()

    const removed = within(panel).getByRole("list", { name: "Removed facts" })
    expect(
      within(removed).getByText("An octopus can live for a day out of water.")
    ).toBeTruthy()
    expect(within(removed).getByText("Removed by Accuracy check")).toBeTruthy()
    expect(within(removed).getByText(/overstates it/)).toBeTruthy()

    // Fetched once; closing and opening again uses the same answer.
    await user.keyboard("{Escape}")
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
    const again = await openCard(ready.topic)
    expect(
      await within(again.panel).findByText(/^Octopuses have two hearts/)
    ).toBeTruthy()
    expect(requests).toEqual(["b_1"])
  })

  it("leaves out what the brief doesn't have: no summary, angle, key points, caveats or removed facts", async () => {
    const { brief } = octopusBrief(ready.topic)
    const bare: BriefDocOut = {
      ...brief,
      summary: null,
      angle: null,
      key_points: [],
      caveats: [],
    }
    serve([ready], { b_1: briefDetail(ready, bare, []) })
    renderWithQuery(<BoardPage />)
    const { panel } = await openCard(ready.topic)

    expect(
      await within(panel).findByText(/^An octopus has three hearts/)
    ).toBeTruthy()
    expect(
      within(panel)
        .getAllByRole("heading", { level: 3 })
        .map((heading) => heading.textContent)
    ).toEqual(["Facts"])
    expect(within(panel).queryByText("null")).toBeNull()
  })

  it("shows a source that isn't http(s) as plain text, never a link", async () => {
    const { brief } = octopusBrief(ready.topic)
    const unsafe: BriefDocOut = {
      ...brief,
      sources: brief.sources.map((source) => ({
        ...source,
        url: "javascript:alert(1)",
      })),
    }
    serve([ready], { b_1: briefDetail(ready, unsafe, []) })
    renderWithQuery(<BoardPage />)
    const { panel } = await openCard(ready.topic)

    await within(panel).findByText(/^An octopus has three hearts/)
    expect(within(panel).queryAllByRole("link")).toHaveLength(0)
    expect(
      within(panel).getAllByText("Why do octopuses have three hearts?").length
    ).toBeGreaterThan(0)
  })

  it("shows the API's text as text, not as markup", async () => {
    const { brief } = octopusBrief(ready.topic)
    const marked: BriefDocOut = {
      ...brief,
      summary: { text: "<b>bold</b> <img src=x>", claim_ids: [] },
    }
    serve([ready], { b_1: briefDetail(ready, marked, []) })
    renderWithQuery(<BoardPage />)
    const { panel } = await openCard(ready.topic)

    expect(
      await within(panel).findByText("<b>bold</b> <img src=x>")
    ).toBeTruthy()
    expect(panel.querySelector("img")).toBeNull()
  })

  it("says when the brief couldn't be loaded, and Retry asks again", async () => {
    const answers: Array<"fail" | "ok"> = ["fail", "ok"]
    const requests: string[] = []
    server.use(
      listHandler(briefList([ready])),
      http.get("*/briefs/:id", () => {
        requests.push("b_1")
        return answers.shift() === "fail"
          ? HttpResponse.error()
          : HttpResponse.json(octopus())
      })
    )
    renderWithQuery(<BoardPage />)
    const { user, panel } = await openCard(ready.topic)

    const alert = await within(panel).findByRole("alert")
    expect(alert.textContent).toMatch("Couldn't load the brief")
    expect(requests).toHaveLength(1)

    await user.click(within(panel).getByRole("button", { name: "Retry" }))
    expect(
      await within(panel).findByText(/^Octopuses have two hearts/)
    ).toBeTruthy()
    expect(within(panel).queryByRole("alert")).toBeNull()
    expect(requests).toHaveLength(2)
  })

  it("keeps the short panel, with no brief request, for running and couldn't-finish cards", async () => {
    const requests = serve(
      [
        briefItem({ id: "b_3", topic: "Tides", card: runningCard(2) }),
        briefItem({
          id: "b_2",
          topic: "El nino",
          card: couldntFinishCard(REASONS.NOT_ENOUGH_SOURCES),
        }),
      ],
      {}
    )
    renderWithQuery(<BoardPage />)
    const tides = await openCard("Tides")
    expect(within(tides.panel).queryByRole("heading", { level: 3 })).toBeNull()
    await tides.user.keyboard("{Escape}")
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())

    const nino = await openCard("El nino")
    expect(
      within(nino.panel).getByText(REASONS.NOT_ENOUGH_SOURCES)
    ).toBeTruthy()
    expect(within(nino.panel).queryByRole("heading", { level: 3 })).toBeNull()
    expect(requests).toEqual([])
  })
})
