import { screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { http, HttpResponse } from "msw"
import { describe, expect, it } from "vitest"

import type { BriefOut, BriefSummaryOut, VideoOut } from "@/api/generated"
import { briefHandler, listHandler } from "@/mocks/handlers"
import {
  briefDetail,
  briefItem,
  briefList,
  madeVideo,
  octopusBrief,
  sampleScript,
  videoReadyCard,
} from "@/mocks/fixtures"
import { TEST_API_URL } from "@/test/apiUrl"
import { panelHeadingsWithoutNoteBox } from "@/test/panelHeadings"
import { renderWithQuery } from "@/test/renderBoard"
import { server } from "@/test/server"

import { BoardPage } from "./BoardPage"

const TOPIC = "How a piston engine works"

function serveVideo(video: VideoOut) {
  const item: BriefSummaryOut = briefItem({
    id: "b_1",
    topic: TOPIC,
    card: videoReadyCard(
      12,
      video.file_present ? "video_ready" : "video_missing"
    ),
  })
  const { brief, removedFacts } = octopusBrief(TOPIC)
  const detail: BriefOut = briefDetail(
    item,
    brief,
    removedFacts,
    sampleScript(5),
    video
  )
  server.use(
    listHandler(briefList([item])),
    briefHandler((id) => (id === "b_1" ? detail : undefined)).handler
  )
}

/** Records each `POST /briefs/{id}/video/show-in-folder` and answers with `answer`. */
function serveShowInFolder(answer: () => Response) {
  const posted: string[] = []
  server.use(
    http.post("*/briefs/:id/video/show-in-folder", ({ params }) => {
      posted.push(typeof params.id === "string" ? params.id : "")
      return answer()
    })
  )
  return posted
}

async function openPanel() {
  const user = userEvent.setup()
  renderWithQuery(<BoardPage />)
  await user.click(
    await screen.findByRole("button", { name: new RegExp(TOPIC) })
  )
  const panel = await screen.findByRole("dialog", { name: TOPIC })
  await within(panel).findByRole("heading", { name: "Video" })
  return { user, panel }
}

describe("a made video in the panel", () => {
  it("plays the video from the API, first in the panel with the script under it, with its cost, labels, notes and credits", async () => {
    serveVideo(madeVideo())
    const { panel } = await openPanel()

    const player = within(panel).getByLabelText(`Video: ${TOPIC}`)
    expect(player.getAttribute("src")).toBe(
      `${TEST_API_URL}/briefs/b_1/video/file`
    )
    const headings = panelHeadingsWithoutNoteBox(panel)
    expect(headings[0]).toBe("Video")
    // The script sits under the video's own sections and above the brief.
    const scriptAt = headings.indexOf("Script")
    expect(scriptAt).toBeGreaterThan(0)
    expect(scriptAt).toBeLessThan(headings.indexOf("Summary"))
    expect(
      within(panel).getByText(
        "Cost $1.30 (Anthropic credit $1.20, OpenRouter $0.10)"
      )
    ).toBeTruthy()
    const labels = within(panel).getByRole("list", {
      name: "Part-name labels",
    })
    expect(
      within(labels)
        .getAllByRole("listitem")
        .map((item) => item.textContent)
    ).toEqual(["Piston", "Connecting rod", "Crankshaft"])
    expect(
      within(panel).getByText(
        "No free photo of Nikolaus Otto; shown as a stand-in"
      )
    ).toBeTruthy()
    const credits = within(panel).getByRole("list", { name: "Credits" })
    expect(
      within(credits).getByRole("link", { name: "Source" }).getAttribute("href")
    ).toBe("https://commons.wikimedia.org/wiki/File:Nikolaus_August_Otto.jpg")
    expect(within(credits).getByText("AI narration (Qwen3 TTS)")).toBeTruthy()
  })

  it("opens Finder with Show in folder, and says so when it can't", async () => {
    serveVideo(madeVideo())
    let answer = () => new HttpResponse(null, { status: 204 })
    const posted = serveShowInFolder(() => answer())
    const { user, panel } = await openPanel()

    await user.click(
      within(panel).getByRole("button", { name: "Show in folder" })
    )
    expect(posted).toEqual(["b_1"])
    expect(within(panel).queryByRole("alert")).toBeNull()

    answer = () =>
      HttpResponse.json(
        { error: "The video file was moved or deleted" },
        { status: 404 }
      )
    await user.click(
      within(panel).getByRole("button", { name: "Show in folder" })
    )
    expect(
      await within(panel).findByText("The video file was moved or deleted")
    ).toBeTruthy()
  })

  it("has no Show in folder when the server isn't on a Mac", async () => {
    serveVideo(madeVideo({ canShowInFolder: false }))
    const { panel } = await openPanel()
    expect(
      within(panel).queryByRole("button", { name: "Show in folder" })
    ).toBeNull()
  })

  it("offers a Download link that saves the video file", async () => {
    serveVideo(madeVideo())
    const { panel } = await openPanel()

    const download = within(panel).getByRole("link", { name: "Download" })
    expect(download.getAttribute("href")).toBe(
      `${TEST_API_URL}/briefs/b_1/video/file?download=true`
    )
    expect(download.hasAttribute("download")).toBe(true)
  })

  it("says Simone isn't allowed to open the file, instead of a player that can't play", async () => {
    const video = madeVideo({ fileState: "cannot_open" })
    serveVideo(video)
    const { panel } = await openPanel()

    expect(
      within(panel).getByText(
        `Simone isn't allowed to open the video file: ${video.video_path ?? ""}`
      )
    ).toBeTruthy()
    expect(within(panel).queryByLabelText(`Video: ${TOPIC}`)).toBeNull()
    expect(within(panel).queryByRole("link", { name: "Download" })).toBeNull()
  })

  it("says where the file was when it was moved or deleted, instead of the player", async () => {
    const video = madeVideo({ filePresent: false })
    serveVideo(video)
    const { panel } = await openPanel()

    expect(
      within(panel).getByText(
        `The video file was moved or deleted: ${video.video_path ?? ""}`
      )
    ).toBeTruthy()
    expect(within(panel).queryByLabelText(`Video: ${TOPIC}`)).toBeNull()
    expect(
      within(panel).queryByRole("button", { name: "Show in folder" })
    ).toBeNull()
    expect(within(panel).queryByRole("link", { name: "Download" })).toBeNull()
    // The cost and credits still show.
    expect(within(panel).getByRole("list", { name: "Credits" })).toBeTruthy()
  })
})

describe("a failed video in the panel", () => {
  it("shows what it cost so far at the top, with no player", async () => {
    serveVideo({
      ...madeVideo(),
      status: "failed",
      cost_usd: 0.61,
      cost_anthropic_usd: 0.25,
      cost_openrouter_usd: 0.36,
    })
    const { panel } = await openPanel()

    expect(
      within(panel).getByText(
        "Cost so far $0.61 (Anthropic credit $0.25, OpenRouter $0.36)"
      )
    ).toBeTruthy()
    expect(within(panel).queryByLabelText(`Video: ${TOPIC}`)).toBeNull()
  })
})
