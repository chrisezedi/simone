import { screen, within } from "@testing-library/react"
import { describe, expect, it } from "vitest"

import { listAllBriefsGet } from "@/api/generated"
import { Board } from "@/board/Board"
import { renderWithQuery } from "@/test/renderBoard"
import { server } from "@/test/server"
import { TEST_API_URL } from "@/test/apiUrl"

import { API_ERRORS, REASONS } from "./fixtures"
import { mockHandlers } from "./mockApi"

const LOADED_AT = Date.parse("2026-11-30T10:00:00Z")
const LATER = LOADED_AT + 10 * 60_000 // every flow has ended

describe("mock mode's fake API", () => {
  it("starts runs as Waiting to start, with the day-one briefs already there", async () => {
    server.use(
      ...mockHandlers({ mode: null, loadedAt: LOADED_AT, now: () => LOADED_AT })
    )
    renderWithQuery(<Board />)

    const researching = await screen.findByRole("region", {
      name: "Researching",
    })
    const bees = await within(researching).findByRole("article", {
      name: /How bees choose a new home/,
    })
    expect(within(bees).getByText("Waiting to start")).toBeTruthy()
    // Research that didn't pass waits in Issues.
    const issues = screen.getByRole("region", { name: "Issues" })
    expect(within(issues).getAllByText(REASONS.RETIRED)).toHaveLength(2)
    const briefReady = screen.getByRole("region", { name: "Brief ready" })
    expect(
      within(briefReady).getByRole("heading", {
        name: "Why octopuses have three hearts",
      })
    ).toBeTruthy()
  })

  it("ends every flow in its scripted state", async () => {
    server.use(
      ...mockHandlers({ mode: null, loadedAt: LOADED_AT, now: () => LATER })
    )
    renderWithQuery(<Board />)

    const researching = await screen.findByRole("region", {
      name: "Researching",
    })
    const briefReady = screen.getByRole("region", { name: "Brief ready" })
    // Research that didn't pass waits in Issues.
    const issues = screen.getByRole("region", { name: "Issues" })
    expect(
      await within(briefReady).findByRole("heading", {
        name: "How bees choose a new home",
      })
    ).toBeTruthy()
    expect(within(issues).getByText(REASONS.FACTS_FAILED)).toBeTruthy()
    // A shortfall names the question the brief was answering.
    expect(
      within(issues).getByText(
        `${REASONS.NOT_ENOUGH_SOURCES_FOR}Is there really a lost city under the Kalahari sand?`
      )
    ).toBeTruthy()
    // Simone's second try that also came up short names the second question.
    const trolley = within(issues).getByRole("article", {
      name: /The 1923 Tokyo trolley strike/,
    })
    expect(within(trolley).getByText("Simone's angle (2nd try):")).toBeTruthy()
    expect(
      within(trolley).getByText(
        `${REASONS.NOT_ENOUGH_FACTS_TO_ANSWER}Why did Tokyo's trolley workers strike in 1923?`
      )
    ).toBeTruthy()
    expect(within(issues).getByText(REASONS.SHOWN_INTERRUPTED)).toBeTruthy()
    expect(within(issues).getByText(REASONS.WENT_WRONG)).toBeTruthy()
    const whale = within(researching).getByRole("article", {
      name: /Whale song dialects/,
    })
    expect(within(whale).getByText("Unknown status")).toBeTruthy()
  })

  it("answers ?status=running with only the running topics, and none once every flow has ended", async () => {
    let now = LOADED_AT
    server.use(
      ...mockHandlers({ mode: null, loadedAt: LOADED_AT, now: () => now })
    )
    const running = async () => {
      const response = await fetch(
        `${TEST_API_URL}/briefs?status=running&limit=100`
      )
      const body: unknown = await response.json()
      return body
    }

    // Every scripted flow is under way at load; the day-one briefs are not running.
    expect(await running()).toMatchObject({
      items: Array.from({ length: 8 }, () => ({ status: "running" })),
    })
    now = LATER
    expect(await running()).toEqual({ items: [], next_cursor: null })
  })

  it("serves the brief of a ready card, with an unsure fact and a removed one, and 404 for any other card", async () => {
    server.use(
      ...mockHandlers({ mode: null, loadedAt: LOADED_AT, now: () => LOADED_AT })
    )
    const get = (id: string) => fetch(`${TEST_API_URL}/briefs/${id}`)

    const ready = await get("b_mock_0003") // Why octopuses have three hearts
    expect(ready.status).toBe(200)
    expect(await ready.json()).toMatchObject({
      topic: "Why octopuses have three hearts",
      brief: {
        claims: expect.arrayContaining([
          expect.objectContaining({ checked: "unsure" }),
        ]),
      },
      removed_facts: [
        expect.objectContaining({ removed_by: "Accuracy check" }),
      ],
    })

    // A brief that passed on Simone's second try carries its first angle.
    const secondTry = await get("b_mock_0004")
    expect(secondTry.status).toBe(200)
    expect(await secondTry.json()).toMatchObject({
      angle_attempt: 2,
      first_angle_question: "Which Antarctic stamp sold for the most in 2026?",
      first_angle_failure: "Not enough facts found",
      brief: {
        angle_question: "Why do collectors prize stamps posted in Antarctica?",
      },
    })

    const running = await get("b_mock_0100") // How bees choose a new home, still running
    expect(running.status).toBe(404)
    expect(await running.json()).toEqual({ error: "not found" })
  })

  it("is unreachable in down mode", async () => {
    server.use(
      ...mockHandlers({
        mode: "down",
        loadedAt: LOADED_AT,
        now: () => LOADED_AT,
      })
    )
    renderWithQuery(<Board />)
    expect(
      await screen.findByText("Couldn't reach Simone", {}, { timeout: 4000 })
    ).toBeTruthy()
  })

  it("accepts a topic with 202 and refuses a rejected one with its error", async () => {
    server.use(
      ...mockHandlers({ mode: null, loadedAt: LOADED_AT, now: () => LOADED_AT })
    )
    const post = (topic: string) =>
      fetch(`${TEST_API_URL}/briefs`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ topic }),
      })

    const accepted = await post("Volcano lightning")
    expect(accepted.status).toBe(202)
    expect(await accepted.json()).toMatchObject({ status: "running" })

    const rejected = await post("please reject me")
    expect(rejected.status).toBe(400)
    expect(await rejected.json()).toEqual({
      error: "topic must be 1–200 characters",
    })

    const tooLong = await post("x".repeat(201))
    expect(tooLong.status).toBe(400)
    expect(await tooLong.json()).toEqual({ error: API_ERRORS.TOPIC })

    const notRunning = await post("not running please")
    expect(notRunning.status).toBe(503)
    expect(await notRunning.json()).toEqual({
      error: "server is not running",
    })

    const shuttingDown = await post("shutdown now")
    expect(shuttingDown.status).toBe(503)
    expect(await shuttingDown.json()).toEqual({
      error: "server is shutting down",
    })

    await expect(post("unreachable on purpose")).rejects.toThrow()
  })

  it("shows every video state, and Make video steps through to Video ready", async () => {
    let now = LOADED_AT
    server.use(
      ...mockHandlers({ mode: null, loadedAt: LOADED_AT, now: () => now })
    )
    const cards = async () => {
      const { data } = await listAllBriefsGet()
      return data?.items.map((item) => ({ id: item.id, ...item.card })) ?? []
    }
    const stateOf = async (id: string) =>
      (await cards()).find((card) => card.id === id)?.state
    const statesShown = (await cards()).map((card) => card.state)
    for (const state of [
      "waiting_for_video",
      "making_video",
      "video_failed",
      "video_ready",
      "video_missing",
    ]) {
      expect(statesShown).toContain(state)
    }

    const make = (id: string) =>
      fetch(`${TEST_API_URL}/briefs/${id}/video`, { method: "POST" })
    const accepted = await make("b_mock_0005")
    expect(accepted.status).toBe(202)
    expect(await stateOf("b_mock_0005")).toBe("waiting_for_video")
    now = LOADED_AT + 3000 + 3 * 4000 + 1000 // the 4th step: finding pictures
    const finding = (await cards()).find((card) => card.id === "b_mock_0005")
    expect(finding?.step).toEqual({
      number: 4,
      total: 7,
      label: "Finding pictures",
    })
    now = LOADED_AT + 60_000
    expect(await stateOf("b_mock_0005")).toBe("video_ready")

    expect((await make("b_mock_0005")).status).toBe(409)

    // Stop a waiting video, then Retry it.
    const stop = (id: string) =>
      fetch(`${TEST_API_URL}/briefs/${id}/video/stop`, { method: "POST" })
    expect((await stop("b_mock_0006")).status).toBe(202)
    expect(await stateOf("b_mock_0006")).toBe("video_failed")
    expect((await stop("b_mock_0006")).status).toBe(409)
    expect((await make("b_mock_0006")).status).toBe(202)
    expect(await stateOf("b_mock_0006")).toBe("waiting_for_video")
  })

  it("has a published card and a card in Issues, and moves cards and saves notes as the API does", async () => {
    server.use(
      ...mockHandlers({ mode: null, loadedAt: LOADED_AT, now: () => LATER })
    )
    const cardOf = async (id: string) => {
      const { data } = await listAllBriefsGet()
      return data?.items.find((item) => item.id === id)?.card
    }
    const columns = async () => {
      const { data } = await listAllBriefsGet()
      return data?.items.map((item) => item.card.column) ?? []
    }
    expect(await columns()).toContain("published")
    expect(await columns()).toContain("issues")

    const moveToIssues = (id: string) =>
      fetch(`${TEST_API_URL}/briefs/${id}/move-to-issues`, { method: "POST" })
    expect((await moveToIssues("b_mock_0001")).status).toBe(200)
    expect((await cardOf("b_mock_0001"))?.column).toBe("issues")
    // Moving it again changes nothing.
    expect((await moveToIssues("b_mock_0001")).status).toBe(200)
    expect((await moveToIssues("b_nobody")).status).toBe(404)

    const saveOwnerNote = (id: string, body: unknown) =>
      fetch(`${TEST_API_URL}/briefs/${id}/note`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      })
    expect(
      (
        await saveOwnerNote("b_mock_0003", {
          text: "  Check it  ",
          addressed: true,
        })
      ).status
    ).toBe(200)
    const noted = await cardOf("b_mock_0003")
    expect([noted?.note, noted?.note_addressed]).toEqual(["Check it", true])
    expect(
      (await saveOwnerNote("b_mock_0003", { text: " ", addressed: true }))
        .status
    ).toBe(200)
    const cleared = await cardOf("b_mock_0003")
    expect([cleared?.note, cleared?.note_addressed]).toEqual([null, false])
    expect(
      (
        await saveOwnerNote("b_mock_0003", {
          text: "x".repeat(5001),
          addressed: false,
        })
      ).status
    ).toBe(400)
    expect((await saveOwnerNote("b_mock_0003", { text: 3 })).status).toBe(400)
    expect(
      (await saveOwnerNote("b_nobody", { text: "Hi", addressed: false })).status
    ).toBe(404)
  })
})
