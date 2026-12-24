import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { http, HttpResponse } from "msw"
import { afterEach, describe, expect, it } from "vitest"

import type { BriefSummaryOut } from "@/api/generated"
import { briefHandler, listHandler } from "@/mocks/handlers"
import {
  VIDEO_REASONS,
  briefItem,
  briefList,
  readyCard,
  runningCard,
  scriptReadyCard,
  videoInScriptReadyCard,
  videoReadyCard,
  videoStep,
} from "@/mocks/fixtures"
import { renderWithQuery } from "@/test/renderBoard"
import { server } from "@/test/server"

import { BoardPage } from "./BoardPage"

const TOPIC = "How a piston engine works"

function item(card: BriefSummaryOut["card"], id = "b_1"): BriefSummaryOut {
  return briefItem({ id, topic: TOPIC, card })
}

/** Serves the board from `items()`, read at request time; no brief is opened here. */
function serve(items: () => BriefSummaryOut[]) {
  server.use(
    listHandler(() => briefList(items())),
    briefHandler(() => undefined).handler
  )
}

/** Records each `POST /briefs/{id}/video` and answers with `answer`. */
function serveMakeVideo(answer: () => Response) {
  const posted: string[] = []
  server.use(
    http.post("*/briefs/:id/video", ({ params }) => {
      posted.push(typeof params.id === "string" ? params.id : "")
      return answer()
    })
  )
  return posted
}

/** Records each `POST /briefs/{id}/video/stop` and answers with `answer`. */
function serveStopVideo(answer: () => Response) {
  const posted: string[] = []
  server.use(
    http.post("*/briefs/:id/video/stop", ({ params }) => {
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

describe("videos on the board", () => {
  it("shows a fourth column, Video ready, holding made videos and ones whose file is gone", async () => {
    serve(() => [
      item(videoReadyCard(14), "b_3"),
      briefItem({
        id: "b_2",
        topic: "Why the sky is blue",
        card: videoReadyCard(9, "video_missing"),
      }),
      briefItem({
        id: "b_1",
        topic: "Honey bees",
        card: videoInScriptReadyCard("making_video", 11, {
          step: videoStep(2, "Timing"),
        }),
      }),
    ])
    renderWithQuery(<BoardPage />)

    const videoReady = await region("Video ready")
    const made = within(videoReady).getByRole("article", {
      name: new RegExp(TOPIC),
    })
    expect(within(made).getByText("Video ready")).toBeTruthy()
    const missing = within(videoReady).getByRole("article", {
      name: /Why the sky is blue/,
    })
    expect(within(missing).getByText("Video file missing")).toBeTruthy()
    expect(
      within(await region("Script ready")).getByText("Honey bees")
    ).toBeTruthy()
    expect(
      screen.getByText(
        "0 researching, 0 briefs ready, 1 script ready, 1 video being made, 2 videos ready"
      )
    ).toBeTruthy()
  })

  it("asks for the video when Make video is pressed, then shows it waiting with no button", async () => {
    let asked = false
    serve(() => [
      item(
        asked
          ? videoInScriptReadyCard("waiting_for_video", 14)
          : scriptReadyCard(14)
      ),
    ])
    const posted = serveMakeVideo(() => {
      asked = true
      return HttpResponse.json(
        { id: "b_1", video_status: "waiting" },
        { status: 202 }
      )
    })
    const user = userEvent.setup()
    renderWithQuery(<BoardPage />)

    const scriptReady = await region("Script ready")
    await user.click(
      within(scriptReady).getByRole("button", { name: "Make video" })
    )

    expect(
      await within(scriptReady).findByText("Waiting for another video…")
    ).toBeTruthy()
    expect(posted).toEqual(["b_1"])
    expect(
      within(scriptReady).queryByRole("button", { name: "Make video" })
    ).toBeNull()
  })

  it("shows the video's step while it is being made", async () => {
    serve(() => [
      item(
        videoInScriptReadyCard("making_video", 14, {
          step: videoStep(4, "Finding pictures"),
        })
      ),
    ])
    renderWithQuery(<BoardPage />)

    const scriptReady = await region("Script ready")
    expect(
      within(scriptReady).getByText("Step 4 of 7: Finding pictures")
    ).toBeTruthy()
    expect(within(scriptReady).getByTestId("step-track")).toBeTruthy()
    expect(
      within(scriptReady).getByRole("article", {
        name: `${TOPIC}: making the video, step 4 of 7, Finding pictures`,
      })
    ).toBeTruthy()
  })

  it("shows a failed video's reason in Script ready", async () => {
    serve(() => [
      item(
        videoInScriptReadyCard("video_failed", 14, {
          reason: VIDEO_REASONS.COST_LIMIT,
        })
      ),
    ])
    renderWithQuery(<BoardPage />)

    const scriptReady = await region("Script ready")
    expect(within(scriptReady).getByText("Video failed")).toBeTruthy()
    expect(within(scriptReady).getByText(VIDEO_REASONS.COST_LIMIT)).toBeTruthy()
  })

  it("shows what each video cost on its card, made or failed", async () => {
    serve(() => [
      item({ ...videoReadyCard(12), video_cost_usd: 1.8737 }, "b_1"),
      item(
        {
          ...videoInScriptReadyCard("video_failed", 14, {
            reason: VIDEO_REASONS.COST_LIMIT,
          }),
          video_cost_usd: 0.6058,
        },
        "b_2"
      ),
    ])
    renderWithQuery(<BoardPage />)

    expect(
      within(await region("Video ready")).getByText("Video $1.87")
    ).toBeTruthy()
    expect(
      within(await region("Script ready")).getByText("Video $0.61")
    ).toBeTruthy()
  })

  it("shows how long each finished stage took, and the total", async () => {
    serve(() => [
      item({
        ...videoReadyCard(12),
        times: {
          research_seconds: 360,
          script_seconds: 50,
          video_seconds: 1680,
          total_seconds: 2090,
        },
      }),
    ])
    renderWithQuery(<BoardPage />)

    const videoReady = await region("Video ready")
    for (const shown of [
      "Research 6 min",
      "Script 50 s",
      "Video 28 min",
      "Total 35 min",
    ]) {
      expect(within(videoReady).getByText(shown)).toBeTruthy()
    }
  })

  it("shows no cost on a card whose video hasn't spent anything", async () => {
    serve(() => [item(videoInScriptReadyCard("waiting_for_video", 14))])
    renderWithQuery(<BoardPage />)

    const scriptReady = await region("Script ready")
    expect(within(scriptReady).queryByText(/^Video \$/)).toBeNull()
  })

  it("shows the API's refusal under the button, and refreshes the board", async () => {
    let madeElsewhere = false
    serve(() => [
      item(
        madeElsewhere
          ? videoInScriptReadyCard("making_video", 14, {
              step: videoStep(1, "Voicing"),
            })
          : scriptReadyCard(14)
      ),
    ])
    serveMakeVideo(() => {
      madeElsewhere = true // another tab pressed Make video first
      return HttpResponse.json(
        { error: "This brief's video is already waiting or being made" },
        { status: 409 }
      )
    })
    const user = userEvent.setup()
    renderWithQuery(<BoardPage />)

    const scriptReady = await region("Script ready")
    await user.click(
      within(scriptReady).getByRole("button", { name: "Make video" })
    )

    expect(
      await within(scriptReady).findByText(
        "This brief's video is already waiting or being made"
      )
    ).toBeTruthy()
    await waitFor(() =>
      expect(within(scriptReady).getByText("Step 1 of 7: Voicing")).toBeTruthy()
    )
  })

  it("says Simone couldn't be reached when the request gets no answer", async () => {
    serve(() => [item(scriptReadyCard(14))])
    serveMakeVideo(() => HttpResponse.error())
    const user = userEvent.setup()
    renderWithQuery(<BoardPage />)

    const scriptReady = await region("Script ready")
    await user.click(
      within(scriptReady).getByRole("button", { name: "Make video" })
    )

    expect(
      await within(scriptReady).findByText("Couldn't reach Simone, try again")
    ).toBeTruthy()
  })

  it("doesn't count videos in Add topic's running number", async () => {
    serve(() => [
      item(videoInScriptReadyCard("making_video", 14), "b_2"),
      briefItem({ id: "b_1", topic: "Honey bees", card: runningCard(2) }),
      briefItem({ id: "b_0", topic: "Bats", card: readyCard(3) }),
    ])
    const user = userEvent.setup()
    renderWithQuery(<BoardPage />)

    await region("Script ready")
    await user.click(screen.getByRole("button", { name: /Add topic/ }))
    expect(await screen.findByText("1 running now")).toBeTruthy()
  })

  it("stops a waiting video with Stop", async () => {
    let stopped = false
    serve(() => [
      item(
        stopped
          ? videoInScriptReadyCard("video_failed", 14, {
              reason: VIDEO_REASONS.STOPPED,
            })
          : videoInScriptReadyCard("waiting_for_video", 14)
      ),
    ])
    const posted = serveStopVideo(() => {
      stopped = true
      return HttpResponse.json(
        { id: "b_1", video_status: "failed" },
        { status: 202 }
      )
    })
    const user = userEvent.setup()
    renderWithQuery(<BoardPage />)

    const scriptReady = await region("Script ready")
    await user.click(within(scriptReady).getByRole("button", { name: "Stop" }))

    expect(
      await within(scriptReady).findByText(VIDEO_REASONS.STOPPED)
    ).toBeTruthy()
    expect(posted).toEqual(["b_1"])
    expect(
      within(scriptReady).queryByRole("button", { name: "Stop" })
    ).toBeNull()
  })

  it("shows Stopping… with no Stop button once Stop was pressed on a video being made", async () => {
    serve(() => [item(videoInScriptReadyCard("stopping_video", 14))])
    renderWithQuery(<BoardPage />)

    const scriptReady = await region("Script ready")
    expect(within(scriptReady).getByText("Stopping…")).toBeTruthy()
    expect(
      within(scriptReady).queryByRole("button", { name: "Stop" })
    ).toBeNull()
  })

  it("retries a failed video, allowing $4 more", async () => {
    let retried = false
    serve(() => [
      item(
        retried
          ? videoInScriptReadyCard("waiting_for_video", 14)
          : videoInScriptReadyCard("video_failed", 14, {
              reason: VIDEO_REASONS.COST_LIMIT,
            })
      ),
    ])
    const posted = serveMakeVideo(() => {
      retried = true
      return HttpResponse.json(
        { id: "b_1", video_status: "waiting" },
        { status: 202 }
      )
    })
    const user = userEvent.setup()
    renderWithQuery(<BoardPage />)

    const scriptReady = await region("Script ready")
    await user.click(
      within(scriptReady).getByRole("button", {
        name: "Retry (allows $4 more)",
      })
    )

    expect(
      await within(scriptReady).findByText("Waiting for another video…")
    ).toBeTruthy()
    expect(posted).toEqual(["b_1"])
  })

  it("shows the API's refusal under Stop", async () => {
    serve(() => [item(videoInScriptReadyCard("making_video", 14))])
    serveStopVideo(() =>
      HttpResponse.json(
        { error: "This brief's video isn't waiting or being made" },
        { status: 409 }
      )
    )
    const user = userEvent.setup()
    renderWithQuery(<BoardPage />)

    const scriptReady = await region("Script ready")
    await user.click(within(scriptReady).getByRole("button", { name: "Stop" }))

    expect(
      await within(scriptReady).findByText(
        "This brief's video isn't waiting or being made"
      )
    ).toBeTruthy()
  })
})
