import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { http, HttpResponse } from "msw"
import { afterEach, describe, expect, it } from "vitest"

import type { BriefSummaryOut } from "@/api/generated"
import { listHandler } from "@/mocks/handlers"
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

import { BoardPage } from "./BoardPage"

const TOPIC = "Why people fear the congo river"

function item(card: BriefSummaryOut["card"], id = "b_1"): BriefSummaryOut {
  return briefItem({ id, topic: TOPIC, card })
}

/** Records each `POST /briefs/{id}/retry` and answers with `answer`. */
function serveRetry(answer: () => Response) {
  const posted: string[] = []
  server.use(
    http.post("*/briefs/:id/retry", ({ params }) => {
      posted.push(typeof params.id === "string" ? params.id : "")
      return answer()
    })
  )
  return posted
}

function researching() {
  return screen.findByRole("region", { name: "Researching" })
}

/** Research that didn't pass waits in Issues. */
function issues() {
  return screen.findByRole("region", { name: "Issues" })
}

afterEach(() => {
  server.events.removeAllListeners()
})

describe("Retry on a research card that didn't pass", () => {
  it("researches the topic again in the failed card's place", async () => {
    let retried = false
    server.use(
      listHandler(() =>
        briefList([
          retried
            ? item(runningCard(1), "b_2")
            : item(failedChecksCard(REASONS.FACTS_FAILED, 7)),
        ])
      )
    )
    const posted = serveRetry(() => {
      retried = true
      return HttpResponse.json(
        { id: "b_2", status: "running" },
        { status: 202 }
      )
    })
    const user = userEvent.setup()
    renderWithQuery(<BoardPage />)

    const issuesColumn = await issues()
    await user.click(
      within(issuesColumn).getByRole("button", { name: "Retry" })
    )

    await waitFor(() => expect(posted).toEqual(["b_1"]))
    // The new run goes back under Researching, and the failed card leaves Issues.
    const researchingColumn = await researching()
    await waitFor(() =>
      expect(
        within(researchingColumn).getByRole("article", { name: /Running/i })
      ).toBeTruthy()
    )
    expect(within(issuesColumn).queryByText(REASONS.FACTS_FAILED)).toBeNull()
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull()
  })

  it("is offered on a card that couldn't finish", async () => {
    server.use(
      listHandler(() =>
        briefList([item(couldntFinishCard(REASONS.WENT_WRONG))])
      )
    )
    renderWithQuery(<BoardPage />)

    const column = await issues()
    expect(within(column).getByRole("button", { name: "Retry" })).toBeTruthy()
  })

  it("is not offered while research runs or once a brief passed", async () => {
    server.use(
      listHandler(() =>
        briefList([item(runningCard(1), "b_1"), item(readyCard(12), "b_2")])
      )
    )
    renderWithQuery(<BoardPage />)

    await researching()
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull()
  })

  it("shows the API's refusal under the button", async () => {
    server.use(
      listHandler(() =>
        briefList([item(failedChecksCard(REASONS.FACTS_FAILED, 7))])
      )
    )
    serveRetry(() =>
      HttpResponse.json(
        { error: "This brief was already retried" },
        { status: 409 }
      )
    )
    const user = userEvent.setup()
    renderWithQuery(<BoardPage />)

    const column = await issues()
    await user.click(within(column).getByRole("button", { name: "Retry" }))

    expect(
      await within(column).findByText("This brief was already retried")
    ).toBeTruthy()
  })

  it("says Simone couldn't be reached when the request gets no answer", async () => {
    server.use(
      listHandler(() =>
        briefList([item(failedChecksCard(REASONS.FACTS_FAILED, 7))])
      )
    )
    serveRetry(() => HttpResponse.error())
    const user = userEvent.setup()
    renderWithQuery(<BoardPage />)

    const column = await issues()
    await user.click(within(column).getByRole("button", { name: "Retry" }))

    expect(
      await within(column).findByText("Couldn't reach Simone, try again")
    ).toBeTruthy()
  })
})
