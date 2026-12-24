import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { http, HttpResponse } from "msw"
import { afterEach, describe, expect, it } from "vitest"

import type { BriefOut, BriefSummaryOut, CardOut } from "@/api/generated"
import { briefHandler, listHandler } from "@/mocks/handlers"
import {
  REASONS,
  briefDetail,
  briefItem,
  briefList,
  couldntFinishCard,
  movedToIssues,
  questionBrief,
  sampleScript,
  scriptReadyCard,
  simonesAngle,
} from "@/mocks/fixtures"
import { renderWithQuery } from "@/test/renderBoard"
import { server } from "@/test/server"

import { BoardPage } from "./BoardPage"

const TOPIC = "Datacenters"
const ANGLE =
  "Why is the power grid struggling to keep up with AI data centers?"
const ANSWER_START = /^Two hearts push blood/

function scriptReadyItem(
  card: CardOut = scriptReadyCard(9, simonesAngle(ANGLE))
) {
  return briefItem({ id: "b_1", topic: TOPIC, card })
}

function serveWithBrief(item: BriefSummaryOut) {
  const { brief, removedFacts } = questionBrief(
    TOPIC,
    simonesAngle(ANGLE),
    true
  )
  const detail: BriefOut = briefDetail(
    item,
    brief,
    removedFacts,
    sampleScript(5)
  )
  server.use(
    listHandler(briefList([item])),
    briefHandler((id) => (id === "b_1" ? detail : undefined)).handler
  )
}

async function openPanel() {
  const user = userEvent.setup()
  renderWithQuery(<BoardPage />)
  await user.click(
    await screen.findByRole("button", { name: new RegExp(TOPIC) })
  )
  const panel = await screen.findByRole("dialog", { name: TOPIC })
  return { user, panel }
}

function summaryTerms(panel: HTMLElement): string[] {
  return Array.from(panel.querySelectorAll("dt")).map(
    (term) => term.textContent ?? ""
  )
}

afterEach(() => {
  server.events.removeAllListeners()
})

describe("the panel's order (owner, 2026-12-24)", () => {
  it("shows the main answer at the top, between Simone's angle and the time, and only once", async () => {
    serveWithBrief(scriptReadyItem())
    const { panel } = await openPanel()

    const answer = await within(panel).findByText(ANSWER_START)
    expect(summaryTerms(panel)).toEqual([
      "Simone's angle",
      "Main answer",
      "Time",
      "Facts",
    ])
    expect(answer.closest("dd")).not.toBeNull()
    expect(within(panel).getAllByText(ANSWER_START)).toHaveLength(1)
    expect(
      within(panel).queryByRole("heading", { name: "Main answer" })
    ).toBeNull()
  })

  it("puts the note under the script, above the brief", async () => {
    serveWithBrief(scriptReadyItem())
    const { panel } = await openPanel()
    await within(panel).findByRole("heading", { name: "Script" })

    const headings = within(panel)
      .getAllByRole("heading", { level: 3 })
      .map((heading) => heading.textContent)
    expect(headings.indexOf("Your note")).toBeGreaterThan(
      headings.indexOf("Script")
    )
    expect(headings.indexOf("Your note")).toBeLessThan(
      headings.indexOf("Summary")
    )
  })

  it("keeps the note under the summary on a card with no brief", async () => {
    server.use(
      listHandler(
        briefList([
          briefItem({
            id: "b_1",
            topic: TOPIC,
            card: couldntFinishCard(REASONS.WENT_WRONG),
          }),
        ])
      )
    )
    const { panel } = await openPanel()
    expect(
      within(panel).getByRole("textbox", { name: "Your note" })
    ).toBeTruthy()
  })
})

describe("Move to Issues in the panel", () => {
  it("moves the card to Issues from its panel, and the panel then says it is there", async () => {
    let moved = false
    const card = scriptReadyCard(9, simonesAngle(ANGLE))
    const item = () => scriptReadyItem(moved ? movedToIssues(card) : card)
    const { brief, removedFacts } = questionBrief(
      TOPIC,
      simonesAngle(ANGLE),
      true
    )
    const posted: string[] = []
    server.use(
      listHandler(() => briefList([item()])),
      briefHandler((id) =>
        id === "b_1"
          ? briefDetail(item(), brief, removedFacts, sampleScript(5))
          : undefined
      ).handler,
      http.post("*/briefs/:id/move-to-issues", ({ params }) => {
        posted.push(typeof params.id === "string" ? params.id : "")
        moved = true
        return HttpResponse.json(movedToIssues(card))
      })
    )
    const { user, panel } = await openPanel()

    await user.click(
      within(panel).getByRole("button", { name: "Move to Issues" })
    )

    expect(posted).toEqual(["b_1"])
    await waitFor(() =>
      expect(
        within(panel).queryByRole("button", { name: "Move to Issues" })
      ).toBeNull()
    )
    expect(screen.getByRole("dialog", { name: TOPIC })).toBe(panel)
  })

  it("is not offered in the panel of a card already in Issues", async () => {
    serveWithBrief(scriptReadyItem(movedToIssues(scriptReadyCard(9))))
    const { panel } = await openPanel()
    expect(
      within(panel).queryByRole("button", { name: "Move to Issues" })
    ).toBeNull()
  })
})
