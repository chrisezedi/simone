import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { http, HttpResponse } from "msw"
import { afterEach, describe, expect, it } from "vitest"

import type { BriefOut, BriefSummaryOut, ScriptOut } from "@/api/generated"
import { briefHandler, listHandler } from "@/mocks/handlers"
import {
  SCRIPT_REASONS,
  briefDetail,
  briefItem,
  briefList,
  octopusBrief,
  readyCard,
  sampleScript,
  scriptFailedCard,
  scriptReadyCard,
  writingScriptCard,
} from "@/mocks/fixtures"
import { renderWithQuery } from "@/test/renderBoard"
import { server } from "@/test/server"

import { refreshBoard } from "./boardQuery"
import { BoardPage } from "./BoardPage"

const TOPIC = "Why octopuses have three hearts"

function item(card: BriefSummaryOut["card"], id = "b_1"): BriefSummaryOut {
  return briefItem({ id, topic: TOPIC, card })
}

function detail(summary: BriefSummaryOut, script: ScriptOut | null): BriefOut {
  const { brief, removedFacts } = octopusBrief(summary.topic)
  return briefDetail(summary, brief, removedFacts, script)
}

/** Serves the board from `items()` and each brief from `briefs()`, both read at request time. */
function serve(
  items: () => BriefSummaryOut[],
  briefs: () => Record<string, BriefOut>
) {
  const brief = briefHandler((id) => briefs()[id])
  server.use(
    listHandler(() => briefList(items())),
    brief.handler
  )
  return brief.requests
}

/** Records each `POST /briefs/{id}/script` and answers with `answer`. */
function serveWriteScript(answer: () => Response) {
  const posted: string[] = []
  server.use(
    http.post("*/briefs/:id/script", ({ params }) => {
      posted.push(typeof params.id === "string" ? params.id : "")
      return answer()
    })
  )
  return posted
}

function region(name: string) {
  return screen.findByRole("region", { name })
}

afterEach(() => {
  server.events.removeAllListeners()
})

describe("scripts on the board", () => {
  it("shows a third column, Script ready, holding the cards whose script is written", async () => {
    serve(
      () => [
        item(scriptReadyCard(14), "b_2"),
        briefItem({ id: "b_1", topic: "Honey bees", card: readyCard(9) }),
      ],
      () => ({})
    )
    renderWithQuery(<BoardPage />)

    const scriptReady = await region("Script ready")
    expect(within(scriptReady).getByText(TOPIC)).toBeTruthy()
    const card = within(scriptReady).getByRole("article", {
      name: new RegExp(TOPIC),
    })
    expect(within(card).getByText("Script ready")).toBeTruthy()
    const briefReady = await region("Brief ready")
    expect(within(briefReady).getByText("Honey bees")).toBeTruthy()
    expect(
      screen.getByText("0 researching, 1 brief ready, 1 script ready")
    ).toBeTruthy()
  })

  it("shows Writing script… on a card whose script is being written, with no button", async () => {
    serve(
      () => [item(writingScriptCard(14))],
      () => ({})
    )
    renderWithQuery(<BoardPage />)

    const briefReady = await region("Brief ready")
    expect(within(briefReady).getByText("Writing script…")).toBeTruthy()
    expect(
      within(briefReady).queryByRole("button", { name: /Write script|Retry/ })
    ).toBeNull()
  })

  it("asks for the script when Write script is pressed, and refreshes the board", async () => {
    let writing = false
    serve(
      () => [item(writing ? writingScriptCard(14) : readyCard(14))],
      () => ({})
    )
    const posted = serveWriteScript(() => {
      writing = true
      return HttpResponse.json(
        { id: "b_1", script_status: "writing" },
        { status: 202 }
      )
    })
    const user = userEvent.setup()
    renderWithQuery(<BoardPage />)

    const briefReady = await region("Brief ready")
    await user.click(
      within(briefReady).getByRole("button", { name: "Write script" })
    )

    await waitFor(() =>
      expect(within(briefReady).getByText("Writing script…")).toBeTruthy()
    )
    expect(posted).toEqual(["b_1"])
    expect(
      within(briefReady).queryByRole("button", { name: "Write script" })
    ).toBeNull()
  })

  it("shows the failed script's reason with Retry, and Retry asks again", async () => {
    serve(
      () => [item(scriptFailedCard(SCRIPT_REASONS.TIMEOUT, 14))],
      () => ({})
    )
    const posted = serveWriteScript(() =>
      HttpResponse.json(
        { id: "b_1", script_status: "writing" },
        { status: 202 }
      )
    )
    const user = userEvent.setup()
    renderWithQuery(<BoardPage />)

    const briefReady = await region("Brief ready")
    expect(
      within(briefReady).getByText("Couldn't write the script")
    ).toBeTruthy()
    expect(within(briefReady).getByText(SCRIPT_REASONS.TIMEOUT)).toBeTruthy()
    await user.click(within(briefReady).getByRole("button", { name: "Retry" }))

    await waitFor(() => expect(posted).toEqual(["b_1"]))
  })

  it("shows the API's refusal under the button", async () => {
    serve(
      () => [item(readyCard(14))],
      () => ({})
    )
    serveWriteScript(() =>
      HttpResponse.json(
        { error: "A script is already being written for this brief" },
        { status: 409 }
      )
    )
    const user = userEvent.setup()
    renderWithQuery(<BoardPage />)

    const briefReady = await region("Brief ready")
    await user.click(
      within(briefReady).getByRole("button", { name: "Write script" })
    )

    expect(
      await within(briefReady).findByText(
        "A script is already being written for this brief"
      )
    ).toBeTruthy()
  })

  it("refreshes the board after a refusal, so a button another tab already pressed goes away", async () => {
    let writingElsewhere = false
    serve(
      () => [item(writingElsewhere ? writingScriptCard(14) : readyCard(14))],
      () => ({})
    )
    serveWriteScript(() => {
      writingElsewhere = true // another tab pressed Write script first
      return HttpResponse.json(
        { error: "A script is already being written for this brief" },
        { status: 409 }
      )
    })
    const user = userEvent.setup()
    renderWithQuery(<BoardPage />)

    const briefReady = await region("Brief ready")
    await user.click(
      within(briefReady).getByRole("button", { name: "Write script" })
    )

    expect(await within(briefReady).findByText("Writing script…")).toBeTruthy()
    expect(
      within(briefReady).queryByRole("button", { name: "Write script" })
    ).toBeNull()
  })

  it("says Simone couldn't be reached when the request gets no answer", async () => {
    serve(
      () => [item(readyCard(14))],
      () => ({})
    )
    serveWriteScript(() => HttpResponse.error())
    const user = userEvent.setup()
    renderWithQuery(<BoardPage />)

    const briefReady = await region("Brief ready")
    await user.click(
      within(briefReady).getByRole("button", { name: "Write script" })
    )

    expect(
      await within(briefReady).findByText("Couldn't reach Simone, try again")
    ).toBeTruthy()
  })
})

describe("the panel of a card with a script", () => {
  it("shows the script to read first, and frame by frame on Frames", async () => {
    const summary = item(scriptReadyCard(14))
    serve(
      () => [summary],
      () => ({ b_1: detail(summary, sampleScript(5)) })
    )
    const user = userEvent.setup()
    renderWithQuery(<BoardPage />)

    await user.click(
      await screen.findByRole("button", { name: new RegExp(TOPIC) })
    )
    const panel = await screen.findByRole("dialog", { name: TOPIC })

    // The brief keeps showing after the script is written.
    expect(
      await within(panel).findByText(/^Octopuses have two hearts/)
    ).toBeTruthy()
    const headings = within(panel)
      .getAllByRole("heading", { level: 3 })
      .map((heading) => heading.textContent)
    expect(headings[0]).toBe("Script")
    // Read: the words alone, the frames' lines joined into one paragraph.
    expect(
      within(panel).getByText(
        "Your heart beats alone. An octopus has three doing the job. " +
          "Two push blood through the gills, one sends it round the body. " +
          "So when it swims, one heart stops, and it would rather crawl."
      )
    ).toBeTruthy()
    expect(
      within(panel).queryByText(/An octopus drifts over a reef/)
    ).toBeNull()
    expect(within(panel).queryByText("Written with prompt v5")).toBeNull()

    await user.click(within(panel).getByRole("button", { name: "Frames" }))

    expect(within(panel).getByText("Written with prompt v5")).toBeTruthy()
    const frames = within(panel).getByRole("list", { name: "Script" })
    const shown = within(frames).getAllByRole("listitem")
    expect(shown).toHaveLength(3)
    const first = shown[0]
    if (first === undefined) throw new Error("no first frame")
    expect(within(first).getByText(/Your heart beats alone/)).toBeTruthy()
    expect(
      within(first).getByText(/An octopus drifts over a reef/)
    ).toBeTruthy()

    await user.click(within(panel).getByRole("button", { name: "Read" }))
    expect(within(panel).queryByRole("list", { name: "Script" })).toBeNull()
  })

  it("shows the brief, and no script yet, on a ready card", async () => {
    const summary = item(readyCard(14))
    serve(
      () => [summary],
      () => ({ b_1: detail(summary, null) })
    )
    const user = userEvent.setup()
    renderWithQuery(<BoardPage />)

    await user.click(
      await screen.findByRole("button", { name: new RegExp(TOPIC) })
    )
    const panel = await screen.findByRole("dialog", { name: TOPIC })

    expect(
      await within(panel).findByText(/^Octopuses have two hearts/)
    ).toBeTruthy()
    expect(within(panel).queryByRole("heading", { name: "Script" })).toBeNull()
  })

  it("fetches the brief again when its card's state changes, so a newly written script shows", async () => {
    let written = false
    const summary = () =>
      item(written ? scriptReadyCard(14) : writingScriptCard(14))
    const requests = serve(
      () => [summary()],
      () => ({
        b_1: detail(summary(), written ? sampleScript(6) : null),
      })
    )
    const user = userEvent.setup()
    const { queryClient } = renderWithQuery(<BoardPage />)

    await user.click(
      await screen.findByRole("button", { name: new RegExp(TOPIC) })
    )
    const panel = await screen.findByRole("dialog", { name: TOPIC })
    expect(
      await within(panel).findByText(/^Octopuses have two hearts/)
    ).toBeTruthy()
    expect(within(panel).queryByText(/^Your heart beats alone/)).toBeNull()

    written = true
    await refreshBoard(queryClient) // as the board does when it sees a card finish

    expect(
      await within(panel).findByText(/^Your heart beats alone/)
    ).toBeTruthy()
    expect(requests.length).toBeGreaterThanOrEqual(2)
  })

  it("shows the script on reopening a panel that was closed while the script was being written", async () => {
    let written = false
    const summary = () =>
      item(written ? scriptReadyCard(14) : writingScriptCard(14))
    serve(
      () => [summary()],
      () => ({
        b_1: detail(summary(), written ? sampleScript(6) : null),
      })
    )
    const user = userEvent.setup()
    const { queryClient } = renderWithQuery(<BoardPage />)
    const openPanel = async () => {
      await user.click(
        await screen.findByRole("button", { name: new RegExp(TOPIC) })
      )
      return screen.findByRole("dialog", { name: TOPIC })
    }

    const firstLook = await openPanel()
    expect(
      await within(firstLook).findByText(/^Octopuses have two hearts/)
    ).toBeTruthy()
    await user.keyboard("{Escape}")
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())

    written = true
    await refreshBoard(queryClient) // the board sees the card finish while the panel is closed
    expect(
      await within(await region("Script ready")).findByText(TOPIC)
    ).toBeTruthy()

    const secondLook = await openPanel()
    expect(
      await within(secondLook).findByText(/^Your heart beats alone/)
    ).toBeTruthy()
  })
})
