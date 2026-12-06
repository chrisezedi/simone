import { screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"

import type { BriefOut, BriefSummaryOut } from "@/api/generated"
import { briefHandler, listHandler } from "@/mocks/handlers"
import {
  REASONS,
  briefDetail,
  briefItem,
  briefList,
  couldntFinishCard,
  octopusBrief,
  ownerQuestion,
  questionBrief,
  readyCard,
  runningCard,
  sampleScript,
  scriptReadyCard,
  simonesAngle,
  simonesSecondAngle,
} from "@/mocks/fixtures"
import { renderWithQuery } from "@/test/renderBoard"
import { server } from "@/test/server"

import { BoardPage } from "./BoardPage"
import { angleLabel } from "./cardDisplay"

/**
 * Angle first: every new brief answers one question. The card shows it under the topic with who
 * asked it ("Your question" or "Simone's angle"); the panel leads with it, then the answer. Old
 * briefs, made before angle first, show as they always did.
 */

const OWNERS = "why do cats purr?"
const SIMONES = "Why was the Spanish election called early?"

function serve(
  items: BriefSummaryOut[],
  briefs: Record<string, BriefOut> = {}
) {
  server.use(
    listHandler(briefList(items)),
    briefHandler((id) => briefs[id]).handler
  )
}

async function cardFor(topic: string) {
  return screen.findByRole("article", { name: new RegExp(topic) })
}

async function openPanel(topic: string) {
  const user = userEvent.setup()
  await user.click(
    await screen.findByRole("button", { name: new RegExp(topic) })
  )
  return screen.findByRole("dialog", { name: topic })
}

describe("the question on the card", () => {
  it("shows the owner's question, labelled, as soon as the run starts", async () => {
    serve([
      briefItem({
        id: "b_1",
        topic: OWNERS,
        card: runningCard(null, ownerQuestion(OWNERS)),
      }),
    ])
    renderWithQuery(<BoardPage />)
    const card = await cardFor("cats")
    expect(within(card).getByText("Your question:")).toBeTruthy()
    expect(within(card).getAllByText(OWNERS)).toHaveLength(2) // the topic and the question
  })

  it("shows Simone's angle, labelled, while the topic is being researched", async () => {
    serve([
      briefItem({
        id: "b_1",
        topic: "Spanish election",
        card: runningCard(3, simonesAngle(SIMONES)),
      }),
    ])
    renderWithQuery(<BoardPage />)
    const card = await cardFor("Spanish election")
    expect(within(card).getByText("Simone's angle:")).toBeTruthy()
    expect(within(card).getByText(SIMONES)).toBeTruthy()
  })

  it("names the question when research came up short", async () => {
    const reason = `${REASONS.NOT_ENOUGH_FACTS_TO_ANSWER}${SIMONES}`
    serve([
      briefItem({
        id: "b_1",
        topic: "Spanish election",
        card: couldntFinishCard(reason, simonesAngle(SIMONES)),
      }),
    ])
    renderWithQuery(<BoardPage />)
    const card = await cardFor("Spanish election")
    expect(within(card).getByText(reason)).toBeTruthy()
    expect(within(card).getByText("Simone's angle:")).toBeTruthy()
  })

  it("shows no question on an old brief", async () => {
    serve([briefItem({ id: "b_1", topic: "El nino", card: readyCard(9) })])
    renderWithQuery(<BoardPage />)
    const card = await cardFor("El nino")
    expect(within(card).queryByText("Your question:")).toBeNull()
    expect(within(card).queryByText("Simone's angle:")).toBeNull()
  })
})

describe("the question in the panel", () => {
  it("leads a passed brief with the question, then the answer, before the summary", async () => {
    const item = briefItem({
      id: "b_1",
      topic: "Octopus hearts",
      card: readyCard(3, simonesAngle(SIMONES)),
    })
    const { brief, removedFacts } = questionBrief(
      item.topic,
      simonesAngle(SIMONES)
    )
    serve([item], { b_1: briefDetail(item, brief, removedFacts) })
    renderWithQuery(<BoardPage />)
    const panel = await openPanel(item.topic)

    const answer = await within(panel).findByText(/^Two hearts push blood/)
    const headings = within(panel)
      .getAllByRole("heading")
      .map((heading) => heading.textContent)
    expect(headings.indexOf("Simone's angle")).toBeGreaterThan(-1)
    expect(headings.indexOf("Simone's angle")).toBeLessThan(
      headings.indexOf("Answer")
    )
    expect(headings.indexOf("Answer")).toBeLessThan(headings.indexOf("Summary"))
    expect(headings).not.toContain("Angle")
    expect(answer).toBeTruthy()
    // The question is in the panel's summary part too, labelled.
    expect(within(panel).getAllByText(SIMONES).length).toBeGreaterThan(0)
  })

  it("labels the owner's own question as theirs", async () => {
    const item = briefItem({
      id: "b_1",
      topic: OWNERS,
      card: readyCard(3, ownerQuestion(OWNERS)),
    })
    const { brief, removedFacts } = questionBrief(
      item.topic,
      ownerQuestion(OWNERS)
    )
    serve([item], { b_1: briefDetail(item, brief, removedFacts) })
    renderWithQuery(<BoardPage />)
    const panel = await openPanel(item.topic)
    await within(panel).findByText(/^Two hearts push blood/)
    expect(
      within(panel).getByRole("heading", { name: "Your question" })
    ).toBeTruthy()
  })

  it("shows an old brief as before: its angle, and no question or answer", async () => {
    const item = briefItem({
      id: "b_1",
      topic: "Why octopuses have three hearts",
      card: readyCard(3),
    })
    const { brief, removedFacts } = octopusBrief(item.topic)
    serve([item], { b_1: briefDetail(item, brief, removedFacts) })
    renderWithQuery(<BoardPage />)
    const panel = await openPanel(item.topic)
    expect(
      await within(panel).findByRole("heading", { name: "Angle" })
    ).toBeTruthy()
    expect(within(panel).queryByRole("heading", { name: "Answer" })).toBeNull()
    expect(within(panel).queryByText("Your question")).toBeNull()
    expect(within(panel).queryByText("Simone's angle")).toBeNull()
  })
})

/**
 * Feature 2: when Simone's own angle comes up short, she tries one more. The card says it is her
 * second try and goes back to "Searching sources"; the panel names the first angle and why it
 * didn't work, whether the second try passed or failed.
 */

const FIRST = "Who won the 1923 trolley vote?"
const FAILURE = "Not enough facts found"
const SECOND = "Why did Tokyo's trolley workers strike in 1923?"
const FIRST_ANGLE_LINE = `First angle: ${FIRST} ${FAILURE}`

describe("Simone's second angle", () => {
  it("labels Simone's second try, and only hers", () => {
    expect(angleLabel("simone", 2)).toBe("Simone's angle (2nd try)")
    expect(angleLabel("simone", 1)).toBe("Simone's angle")
    expect(angleLabel("simone", null)).toBe("Simone's angle")
    expect(angleLabel("owner", 1)).toBe("Your question")
  })

  it("shows the second try on the card, back at Searching sources", async () => {
    serve([
      briefItem({
        id: "b_1",
        topic: "The 1923 Tokyo trolley strike",
        card: runningCard(2, simonesSecondAngle(SECOND, FIRST, FAILURE)),
      }),
    ])
    renderWithQuery(<BoardPage />)
    const card = await cardFor("Tokyo trolley strike")
    expect(within(card).getByText("Simone's angle (2nd try):")).toBeTruthy()
    expect(within(card).getByText(SECOND)).toBeTruthy()
    expect(within(card).getByText(/Searching sources/)).toBeTruthy()
    expect(within(card).queryByText(FIRST)).toBeNull() // the first angle is the panel's
  })

  it("names the first angle and why it failed in the panel of a failed second try", async () => {
    const reason = `${REASONS.NOT_ENOUGH_FACTS_TO_ANSWER}${SECOND}`
    serve([
      briefItem({
        id: "b_1",
        topic: "The 1923 Tokyo trolley strike",
        card: couldntFinishCard(
          reason,
          simonesSecondAngle(SECOND, FIRST, FAILURE)
        ),
      }),
    ])
    renderWithQuery(<BoardPage />)
    const panel = await openPanel("The 1923 Tokyo trolley strike")
    expect(within(panel).getByText("Simone's angle (2nd try)")).toBeTruthy()
    expect(within(panel).getByText(FIRST_ANGLE_LINE)).toBeTruthy()
    expect(within(panel).getByText(reason)).toBeTruthy()
  })

  it("names the first angle in the summary and the brief of a passed second try", async () => {
    const angle = simonesSecondAngle(SECOND, FIRST, FAILURE)
    const item = briefItem({
      id: "b_1",
      topic: "Octopus hearts",
      card: readyCard(3, angle),
    })
    const { brief, removedFacts } = questionBrief(item.topic, angle)
    serve([item], { b_1: briefDetail(item, brief, removedFacts) })
    renderWithQuery(<BoardPage />)
    const panel = await openPanel(item.topic)

    await within(panel).findByText(/^Two hearts push blood/)
    expect(
      within(panel).getByRole("heading", { name: "Simone's angle (2nd try)" })
    ).toBeTruthy()
    // Once under the question in the summary, once under it in the brief.
    expect(within(panel).getAllByText(FIRST_ANGLE_LINE)).toHaveLength(2)
  })

  it("shows no first angle on a first try", async () => {
    const item = briefItem({
      id: "b_1",
      topic: "Octopus hearts",
      card: readyCard(3, simonesAngle(SIMONES)),
    })
    const { brief, removedFacts } = questionBrief(
      item.topic,
      simonesAngle(SIMONES)
    )
    serve([item], { b_1: briefDetail(item, brief, removedFacts) })
    renderWithQuery(<BoardPage />)
    const panel = await openPanel(item.topic)
    await within(panel).findByText(/^Two hearts push blood/)
    expect(within(panel).queryByText(/^First angle:/)).toBeNull()
  })
})

/**
 * Feature 3: the script answers the brief's question. The panel says which question, just above
 * the script's frames; an old brief's script shows nothing extra.
 */

describe("the question above the script", () => {
  it("shows Answers: <question> above the frames of a question brief's script", async () => {
    const item = briefItem({
      id: "b_1",
      topic: "Octopus hearts",
      card: scriptReadyCard(3, simonesAngle(SIMONES)),
    })
    const { brief, removedFacts } = questionBrief(
      item.topic,
      simonesAngle(SIMONES)
    )
    serve([item], {
      b_1: briefDetail(item, brief, removedFacts, sampleScript(4)),
    })
    renderWithQuery(<BoardPage />)
    const panel = await openPanel(item.topic)

    const frames = await within(panel).findByRole("list", { name: "Script" })
    const answersLine = within(panel).getByText(`Answers: ${SIMONES}`)
    const scriptSection = frames.closest("section")
    expect(scriptSection).not.toBeNull()
    expect(scriptSection?.contains(answersLine)).toBe(true)
    // Above the frames: the line comes before the list in the page's order.
    expect(
      answersLine.compareDocumentPosition(frames) &
        Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy()
  })

  it("shows nothing extra above an old brief's script", async () => {
    const item = briefItem({
      id: "b_1",
      topic: "Why octopuses have three hearts",
      card: scriptReadyCard(3),
    })
    const { brief, removedFacts } = octopusBrief(item.topic)
    serve([item], {
      b_1: briefDetail(item, brief, removedFacts, sampleScript(3)),
    })
    renderWithQuery(<BoardPage />)
    const panel = await openPanel(item.topic)

    await within(panel).findByRole("list", { name: "Script" })
    expect(within(panel).queryByText(/^Answers:/)).toBeNull()
  })
})
