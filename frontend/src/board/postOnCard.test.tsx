import { act, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

import type { BriefSummaryOut, CardDeliveryOut } from "@/api/generated"
import { briefHandler, listHandler } from "@/mocks/handlers"
import {
  briefDetail,
  briefItem,
  briefList,
  cardDelivery,
  madeVideo,
  octopusBrief,
  SAMPLE_INSTAGRAM_ADDRESS,
  SAMPLE_YOUTUBE_ADDRESS,
  videoReadyCard,
} from "@/mocks/fixtures"
import { advance, SLACK_MS, useFakeTimers } from "@/test/fakeTime"
import { renderWithQuery } from "@/test/renderBoard"
import { server } from "@/test/server"

import { BOARD_LIMIT, BOARD_POLL_MS, boardQueryKey } from "./boardQuery"
import { Board } from "./Board"
import { BoardPage } from "./BoardPage"

const FULL = `limit=${BOARD_LIMIT}`
const ACTIVE = `active=true&limit=${BOARD_LIMIT}`

function videoCard(writingPost: boolean, cost: number): BriefSummaryOut {
  return briefItem({
    id: "b_1",
    topic: "How a piston engine works",
    card: {
      ...videoReadyCard(12),
      is_writing_post: writingPost,
      video_cost_usd: cost,
    },
  })
}

afterEach(() => {
  server.events.removeAllListeners()
})

describe("a post being written, on the card", () => {
  beforeEach(() => {
    useFakeTimers()
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it("says Writing post…, polls while it is written, then reads the full list once so the cost updates", async () => {
    let writing = true
    const gets: string[] = []
    server.events.on("request:start", ({ request }) => {
      if (request.method === "GET")
        gets.push(new URL(request.url).search.slice(1))
    })
    server.use(
      listHandler(() => briefList([videoCard(writing, writing ? 1.3 : 1.31)]))
    )
    renderWithQuery(<Board />)
    await advance(0)
    expect(screen.getByText("Writing post…")).toBeTruthy()
    expect(screen.getByText("Video $1.30")).toBeTruthy()

    await advance(BOARD_POLL_MS + SLACK_MS)
    expect(gets).toEqual([FULL, ACTIVE])

    writing = false
    await advance(BOARD_POLL_MS + SLACK_MS)
    expect(gets).toEqual([FULL, ACTIVE, ACTIVE, FULL])
    expect(screen.queryByText("Writing post…")).toBeNull()
    expect(screen.getByText("Video $1.31")).toBeTruthy()

    await advance(2 * BOARD_POLL_MS)
    expect(gets).toHaveLength(4)
  }, 30_000)
})

function cardSentTo(...deliveries: CardDeliveryOut[]): BriefSummaryOut {
  return briefItem({
    id: "b_1",
    topic: "How a piston engine works",
    card: { ...videoReadyCard(12), deliveries },
  })
}

describe("each account the video was sent to, on the card", () => {
  it("has a link for each platform that has the video", async () => {
    server.use(
      listHandler(
        briefList([
          cardSentTo(
            cardDelivery(),
            cardDelivery({
              platform: "instagram",
              address: SAMPLE_INSTAGRAM_ADDRESS,
            })
          ),
        ])
      )
    )
    renderWithQuery(<Board />)
    expect(
      await screen.findByRole("link", { name: /^YouTube/ })
    ).toHaveProperty("href", SAMPLE_YOUTUBE_ADDRESS)
    expect(screen.getByRole("link", { name: /^Instagram/ })).toHaveProperty(
      "href",
      SAMPLE_INSTAGRAM_ADDRESS
    )
  })

  it("keeps one platform's link beside the other's failure", async () => {
    server.use(
      listHandler(
        briefList([
          cardSentTo(
            cardDelivery(),
            cardDelivery({
              platform: "instagram",
              status: "failed",
              address: null,
              failure_reason: "Instagram didn't accept the video.",
            })
          ),
        ])
      )
    )
    renderWithQuery(<Board />)
    expect(await screen.findByRole("link", { name: /^YouTube/ })).toBeTruthy()
    expect(
      screen.getByText(
        "Not posted to Instagram. Instagram didn't accept the video."
      )
    ).toBeTruthy()
  })

  it("keeps asking while any platform is still being posted to", async () => {
    useFakeTimers()
    try {
      let status: CardDeliveryOut["status"] = "posting"
      server.use(
        listHandler(() =>
          briefList([
            cardSentTo(
              cardDelivery(),
              cardDelivery({
                platform: "instagram",
                status,
                address: status === "posted" ? SAMPLE_INSTAGRAM_ADDRESS : null,
              })
            ),
          ])
        )
      )
      renderWithQuery(<Board />)
      await advance(0)
      expect(screen.getByText("Posting to Instagram…")).toBeTruthy()
      expect(screen.getByRole("link", { name: /^YouTube/ })).toBeTruthy()

      status = "posted"
      await advance(BOARD_POLL_MS + SLACK_MS)
      expect(screen.getByRole("link", { name: /^Instagram/ })).toBeTruthy()
    } finally {
      vi.useRealTimers()
    }
  }, 30_000)
})

describe("the video panel's cost", () => {
  it("is read again when the card's cost changes, so it agrees with the card", async () => {
    const item = videoCard(false, 1.3)
    const { brief, removedFacts } = octopusBrief(item.topic)
    const detail = briefDetail(item, brief, removedFacts, null, madeVideo())
    const { handler, requests } = briefHandler(() => detail)
    server.use(listHandler(briefList([item])), handler)
    const user = userEvent.setup()
    const { queryClient } = renderWithQuery(<BoardPage />)
    await user.click(
      await screen.findByRole("button", { name: /How a piston engine works/ })
    )
    const panel = await screen.findByRole("dialog", {
      name: "How a piston engine works",
    })
    await within(panel).findByRole("heading", { name: "Video" })
    expect(requests).toEqual(["b_1"])

    await act(async () => {
      queryClient.setQueryData(
        boardQueryKey,
        briefList([videoCard(false, 1.31)])
      )
    })

    await vi.waitFor(() => expect(requests).toEqual(["b_1", "b_1"]))
  })
})
