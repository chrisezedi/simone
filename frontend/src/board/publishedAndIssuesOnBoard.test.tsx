import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { http, HttpResponse } from "msw"
import { afterEach, describe, expect, it } from "vitest"

import type { BriefSummaryOut, CardOut } from "@/api/generated"
import { listHandler } from "@/mocks/handlers"
import {
  REASONS,
  SAMPLE_YOUTUBE_ADDRESS,
  briefItem,
  briefList,
  failedChecksCard,
  movedToIssues,
  publishedCard,
  readyCard,
  videoReadyCard,
  withOwnerNote,
} from "@/mocks/fixtures"
import { renderWithQuery } from "@/test/renderBoard"
import { server } from "@/test/server"

import { Board } from "./Board"
import { BoardPage } from "./BoardPage"

function item(id: string, topic: string, card: CardOut): BriefSummaryOut {
  return briefItem({ id, topic, card })
}

function region(name: string) {
  return screen.findByRole("region", { name })
}

function cardIn(column: HTMLElement, topic: string) {
  return within(column).getByRole("article", { name: new RegExp(topic) })
}

/** Records each `POST /briefs/{id}/move-to-issues` and answers with `answer`. */
function serveMoveToIssues(answer: (id: string) => Response) {
  const moved: string[] = []
  server.use(
    http.post("*/briefs/:id/move-to-issues", ({ params }) => {
      const id = typeof params.id === "string" ? params.id : ""
      moved.push(id)
      return answer(id)
    })
  )
  return moved
}

afterEach(() => {
  server.events.removeAllListeners()
})

describe("the Published column", () => {
  it("holds posted videos, with their YouTube link, and not Video ready", async () => {
    server.use(
      listHandler(
        briefList([
          item("b_3", "How bridges stay up", publishedCard(15)),
          item(
            "b_2",
            "Why the sky is blue",
            publishedCard(11, "video_missing")
          ),
          item("b_1", "How glaciers move", videoReadyCard(13)),
        ])
      )
    )
    renderWithQuery(<Board />)

    const published = await region("Published")
    const videoReady = await region("Video ready")
    const bridges = cardIn(published, "How bridges stay up")
    expect(
      within(bridges)
        .getByRole("link", { name: /YouTube/ })
        .getAttribute("href")
    ).toBe(SAMPLE_YOUTUBE_ADDRESS)
    expect(cardIn(published, "Why the sky is blue")).toBeTruthy()
    expect(within(videoReady).queryByText("How bridges stay up")).toBeNull()
    expect(cardIn(videoReady, "How glaciers move")).toBeTruthy()
    expect(
      screen.getByText(
        "0 researching, 0 briefs ready, 0 scripts ready, 1 video ready, 2 published"
      )
    ).toBeTruthy()
  })

  it("says what will appear there while it is empty", async () => {
    server.use(listHandler(briefList([])))
    renderWithQuery(<Board />)

    const published = await region("Published")
    expect(
      within(published).getByText("Posted videos appear here")
    ).toBeTruthy()
    const issues = await region("Issues")
    expect(
      within(issues).getByText(
        "Failed research and cards you move here wait to be looked at"
      )
    ).toBeTruthy()
  })

  it("puts the columns in the board's order", async () => {
    server.use(listHandler(briefList([])))
    renderWithQuery(<Board />)
    await region("Issues")

    expect(
      screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent)
    ).toEqual([
      "Researching",
      "Brief ready",
      "Script ready",
      "Video ready",
      "Published",
      "Issues",
    ])
  })
})

describe("the Issues column", () => {
  it("holds the cards moved there, keeping their own buttons", async () => {
    server.use(
      listHandler(
        briefList([
          item(
            "b_1",
            "Lost cities",
            movedToIssues(failedChecksCard(REASONS.FACTS_FAILED, 6))
          ),
        ])
      )
    )
    renderWithQuery(<Board />)

    const issues = await region("Issues")
    const lost = cardIn(issues, "Lost cities")
    expect(within(lost).getByRole("button", { name: "Retry" })).toBeTruthy()
    expect(
      within(lost).queryByRole("button", { name: "Move to Issues" })
    ).toBeNull()
    expect(
      within(await region("Researching")).queryByText("Lost cities")
    ).toBeNull()
    expect(
      screen.getByText(
        "0 researching, 0 briefs ready, 0 scripts ready, 1 in Issues"
      )
    ).toBeTruthy()
  })
})

describe("Move to Issues on a card", () => {
  it("moves the card to Issues without opening its panel", async () => {
    let moved = false
    const readyBrief = readyCard(6)
    server.use(
      listHandler(() =>
        briefList([
          item(
            "b_1",
            "Lost cities",
            moved ? movedToIssues(readyBrief) : readyBrief
          ),
        ])
      )
    )
    const posted = serveMoveToIssues(() => {
      moved = true
      return HttpResponse.json(movedToIssues(readyBrief))
    })
    const user = userEvent.setup()
    renderWithQuery(<BoardPage />)

    const briefReady = await region("Brief ready")
    await user.click(
      within(cardIn(briefReady, "Lost cities")).getByRole("button", {
        name: "Move to Issues",
      })
    )

    expect(posted).toEqual(["b_1"])
    const issues = await region("Issues")
    await waitFor(() => expect(cardIn(issues, "Lost cities")).toBeTruthy())
    expect(within(briefReady).queryByText("Lost cities")).toBeNull()
    expect(screen.queryByRole("dialog")).toBeNull()
  })

  it("keeps saying Published on a posted video moved to Issues", async () => {
    server.use(
      listHandler(
        briefList([
          item("b_1", "How bridges stay up", movedToIssues(publishedCard(15))),
        ])
      )
    )
    renderWithQuery(<Board />)

    const issues = await region("Issues")
    const bridges = cardIn(issues, "How bridges stay up")
    expect(within(bridges).getByText("Published")).toBeTruthy()
    expect(within(bridges).queryByText("Video ready")).toBeNull()
  })

  it("is offered on a published card too", async () => {
    server.use(
      listHandler(
        briefList([item("b_1", "How bridges stay up", publishedCard(15))])
      )
    )
    renderWithQuery(<Board />)

    const published = await region("Published")
    expect(
      within(cardIn(published, "How bridges stay up")).getByRole("button", {
        name: "Move to Issues",
      })
    ).toBeTruthy()
  })

  it("shows the API's refusal under the button", async () => {
    server.use(
      listHandler(briefList([item("b_1", "Lost cities", readyCard(6))]))
    )
    serveMoveToIssues(() =>
      HttpResponse.json({ error: "brief not found" }, { status: 404 })
    )
    const user = userEvent.setup()
    renderWithQuery(<Board />)

    const briefReady = await region("Brief ready")
    await user.click(
      within(briefReady).getByRole("button", { name: "Move to Issues" })
    )

    expect(await within(briefReady).findByText("brief not found")).toBeTruthy()
  })

  it("says Simone couldn't be reached when the request gets no answer", async () => {
    server.use(
      listHandler(briefList([item("b_1", "Lost cities", readyCard(6))]))
    )
    serveMoveToIssues(() => HttpResponse.error())
    const user = userEvent.setup()
    renderWithQuery(<Board />)

    const briefReady = await region("Brief ready")
    await user.click(
      within(briefReady).getByRole("button", { name: "Move to Issues" })
    )

    expect(
      await within(briefReady).findByText("Couldn't reach Simone, try again")
    ).toBeTruthy()
  })
})

describe("a card's note, on the board", () => {
  it("shows Note on a card with a note, and Note · Addressed once it is addressed", async () => {
    server.use(
      listHandler(
        briefList([
          item(
            "b_2",
            "How bridges stay up",
            withOwnerNote(publishedCard(15), "Check the title")
          ),
          item(
            "b_1",
            "How glaciers move",
            withOwnerNote(videoReadyCard(13), "Music too loud", true)
          ),
          item("b_0", "Why cats purr", videoReadyCard(9)),
        ])
      )
    )
    renderWithQuery(<Board />)

    const published = await region("Published")
    const videoReady = await region("Video ready")
    expect(
      within(cardIn(published, "How bridges stay up")).getByText("Note")
    ).toBeTruthy()
    expect(
      within(cardIn(videoReady, "How glaciers move")).getByText(
        "Note · Addressed"
      )
    ).toBeTruthy()
    expect(
      within(cardIn(videoReady, "Why cats purr")).queryByText(/^Note/)
    ).toBeNull()
  })
})
