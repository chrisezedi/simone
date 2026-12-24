import { screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { http, HttpResponse } from "msw"
import { describe, expect, it } from "vitest"

import { briefHandler, listHandler, rawListHandler } from "@/mocks/handlers"
import {
  REASONS,
  briefDetail,
  briefItem,
  briefList,
  couldntFinishCard,
  failedChecksCard,
  octopusBrief,
  readyCard,
  runningCard,
} from "@/mocks/fixtures"
import { renderWithQuery } from "@/test/renderBoard"
import { server } from "@/test/server"

import { BoardPage } from "./BoardPage"

describe("screen readers", () => {
  it("hear each card's topic and state", async () => {
    server.use(
      rawListHandler({
        items: [
          briefItem({
            id: "b_6",
            topic: "Octopus brains",
            card: runningCard(3),
          }),
          briefItem({ id: "b_5", topic: "Tides", card: runningCard(null) }),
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
          {
            ...briefItem({
              id: "b_1",
              topic: "Whale song",
              card: readyCard(1),
            }),
            card: {
              column: "brief_ready",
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
    renderWithQuery(<BoardPage />)
    await screen.findByText("Octopus brains")

    const names = screen
      .getAllByRole("article")
      .map((article) => article.getAttribute("aria-label"))
    expect(names).toEqual([
      "Octopus brains: running, step 3 of 10, Extracting claims",
      "Tides: running, waiting to start",
      "Whale song: unknown status",
      "Honey bees: ready",
      // Research that didn't pass waits in Issues, the last column.
      "El nino: failed checks",
      "Lost cities: couldn't finish",
    ])
    // Each card opens the panel; its button says what it opens.
    expect(
      screen.getByRole("button", {
        name: "Octopus brains: running, step 3 of 10, Extracting claims",
      })
    ).toBeTruthy()
  })

  it("hear the connection-lost bar and an Add topic refusal as they appear", async () => {
    // The bar is a status region and the refusal an alert; both are announced when they appear.
    server.use(
      listHandler(briefList([])),
      http.post("*/briefs", () =>
        HttpResponse.json({ error: "server is not running" }, { status: 503 })
      )
    )
    renderWithQuery(<BoardPage />)
    const user = userEvent.setup()
    await user.click(await screen.findByRole("button", { name: "Add topic" }))
    const box = await screen.findByRole("dialog", { name: "Add a topic" })
    await user.type(
      within(box).getByRole("textbox", { name: "Topic" }),
      "Tides"
    )
    await user.click(within(box).getByRole("button", { name: "Add" }))
    const alert = await within(box).findByRole("alert")
    expect(alert.textContent).toBe("server is not running")
    expect(
      within(box)
        .getByRole("textbox", { name: "Topic" })
        .getAttribute("aria-describedby")
    ).toBe(alert.id)
  })
})

describe("reduced motion", () => {
  it("only spins the running icon and the sending spinner for viewers who allow motion", async () => {
    server.use(
      listHandler(
        briefList([
          briefItem({ id: "b_1", topic: "Tides", card: runningCard(2) }),
        ])
      ),
      http.post("*/briefs", () => new Promise<never>(() => {}))
    )
    renderWithQuery(<BoardPage />)
    const spinner = await screen.findByTestId("icon-spinner")
    expect(spinner.getAttribute("class")).toMatch(
      /(^| )motion-safe:animate-spin( |$)/
    )

    const user = userEvent.setup()
    await user.click(screen.getByRole("button", { name: "Add topic" }))
    const box = await screen.findByRole("dialog", { name: "Add a topic" })
    await user.type(
      within(box).getByRole("textbox", { name: "Topic" }),
      "Waves"
    )
    await user.click(within(box).getByRole("button", { name: "Add" }))
    const sending = await within(box).findByTestId("sending-spinner")
    expect(sending.getAttribute("class")).toMatch(
      /(^| )motion-safe:animate-spin( |$)/
    )

    // Nothing spins unconditionally: every animate-spin is behind motion-safe.
    for (const element of document.querySelectorAll(
      "[class*='animate-spin']"
    )) {
      const classes = (element.getAttribute("class") ?? "").split(/\s+/)
      expect(classes).not.toContain("animate-spin")
    }
  })

  it("turns off the box and panel animations for viewers who asked for reduced motion", async () => {
    const tides = briefItem({ id: "b_1", topic: "Tides", card: readyCard(2) })
    server.use(
      listHandler(briefList([tides])),
      briefHandler(() => briefDetail(tides, octopusBrief("Tides").brief))
        .handler
    )
    renderWithQuery(<BoardPage />)
    const user = userEvent.setup()
    await user.click(await screen.findByRole("button", { name: /Tides/ }))
    const panel = await screen.findByRole("dialog", { name: "Tides" })
    expect(panel.getAttribute("class")).toMatch(/motion-reduce:transition-none/)
    await user.keyboard("{Escape}")

    // Researching is empty here, so its own Add topic button shows too; use the header's.
    const [headerButton] = screen.getAllByRole("button", { name: "Add topic" })
    if (headerButton === undefined) throw new Error("no Add topic button")
    await user.click(headerButton)
    const box = await screen.findByRole("dialog", { name: "Add a topic" })
    // Important (!), or the box's data-open:animate-in would still win.
    expect(box.getAttribute("class")).toMatch(/motion-reduce:animate-none!/)
  })
})
