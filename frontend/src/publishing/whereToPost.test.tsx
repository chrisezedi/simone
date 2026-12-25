import { act, screen, waitFor, within } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"

import { postQueryKey } from "@/api/postDraft"
import {
  instagramPostAccount,
  samplePost,
  youTubePostAccount,
} from "@/mocks/fixtures"
import { openReviewOf } from "@/test/openReview"
import { refusal, VIDEO_ID } from "@/test/servePost"

const POST = { name: "Post" }

function instagramTick(review: HTMLElement) {
  return within(review).getByRole("checkbox", { name: /^Instagram/ })
}
function youTubeTick(review: HTMLElement) {
  return within(review).getByRole("checkbox", { name: /^YouTube/ })
}
function privacyChoice(review: HTMLElement, name: string) {
  return within(review).getByRole("radio", { name })
}

describe("where to post", () => {
  it("has a ticked box for each connected account, named with its account", async () => {
    const { review } = await openReviewOf(samplePost())
    const group = within(review).getByRole("group", { name: "Where to post" })
    expect(
      within(group)
        .getAllByRole("checkbox")
        .map((box) => box.closest("label")?.textContent)
    ).toEqual(["YouTube @example_channel", "Instagram @example_account"])
    expect(youTubeTick(group)).toHaveProperty("checked", true)
    expect(instagramTick(group)).toHaveProperty("checked", true)
    expect(
      within(group).getByText("Instagram posts are always public.")
    ).toBeTruthy()
  })

  it("can be ticked with the keyboard", async () => {
    const { user, review } = await openReviewOf(samplePost())
    youTubeTick(review).focus()
    await user.keyboard(" ")
    expect(youTubeTick(review)).toHaveProperty("checked", false)
  })

  it("has no box for an account that isn't connected, and says what to do", async () => {
    const onNavigate = vi.fn()
    const { user, review } = await openReviewOf(
      samplePost({
        accounts: [
          youTubePostAccount({
            account_name: null,
            connection_status: "not_connected",
            connection_problem: "Connect it on the Connected accounts page.",
          }),
          instagramPostAccount({
            account_name: null,
            connection_status: "not_connected",
            connection_problem:
              "Add INSTAGRAM_ACCESS_TOKEN to .env, then restart Simone.",
          }),
        ],
      }),
      { onNavigate }
    )
    expect(within(review).queryByRole("checkbox")).toBeNull()
    expect(
      within(review).getByText(
        "Add INSTAGRAM_ACCESS_TOKEN to .env, then restart Simone."
      )
    ).toBeTruthy()
    expect(within(review).getByRole("button", POST)).toHaveProperty(
      "disabled",
      true
    )
    await user.click(
      within(review).getByRole("link", { name: "Connected accounts page" })
    )
    expect(onNavigate).toHaveBeenCalledWith("connected-accounts")
  })

  it("saves the text before opening the Connected accounts page, and asks when it can't", async () => {
    const onNavigate = vi.fn()
    const { api, user, review } = await openReviewOf(
      samplePost({
        accounts: [
          youTubePostAccount({
            connection_status: "not_connected",
            connection_problem: "Connect it on the Connected accounts page.",
          }),
          instagramPostAccount(),
        ],
      }),
      { onNavigate }
    )
    api.answerEdit = () => refusal(503, "The database is down.")
    await user.type(within(review).getByRole("textbox", { name: "Title" }), "!")
    await user.click(
      within(review).getByRole("link", { name: "Connected accounts page" })
    )
    expect(
      await within(review).findByRole("group", {
        name: "Leave without saving?",
      })
    ).toBeTruthy()
    expect(onNavigate).not.toHaveBeenCalled()
  })

  it("can't tick an account the video can't go to, and says why; the other still works", async () => {
    const reason = "YouTube Shorts can be at most 3 minutes"
    const { review } = await openReviewOf(
      samplePost({
        accounts: [
          youTubePostAccount({ cannot_post_reason: reason }),
          instagramPostAccount(),
        ],
      })
    )
    expect(youTubeTick(review)).toHaveProperty("disabled", true)
    expect(youTubeTick(review)).toHaveProperty("checked", false)
    expect(within(review).getByText(reason)).toBeTruthy()
    expect(within(review).getByRole("button", POST)).toHaveProperty(
      "disabled",
      false
    )
  })
})

describe("Instagram's tick and who can see the video on YouTube", () => {
  it("is unticked by Private, can be ticked again, and Public leaves the owner's tick alone", async () => {
    const { user, review } = await openReviewOf(samplePost())
    await user.click(privacyChoice(review, "Private"))
    expect(instagramTick(review)).toHaveProperty("checked", false)
    expect(
      within(review).getByText(
        "Instagram posts are always public, so this was left unticked. Tick it to post there anyway."
      )
    ).toBeTruthy()

    await user.click(instagramTick(review))
    expect(instagramTick(review)).toHaveProperty("checked", true)
    expect(
      within(review).getByText("Instagram posts are always public.")
    ).toBeTruthy()
    await user.click(privacyChoice(review, "Public"))
    expect(instagramTick(review)).toHaveProperty("checked", true)
    await user.click(privacyChoice(review, "Unlisted"))
    expect(instagramTick(review)).toHaveProperty("checked", false)
  })

  it("is ticked again by Public when choosing Unlisted had unticked it", async () => {
    const { user, review } = await openReviewOf(samplePost())
    await user.click(privacyChoice(review, "Unlisted"))
    await user.click(privacyChoice(review, "Private"))
    await user.click(privacyChoice(review, "Public"))
    expect(instagramTick(review)).toHaveProperty("checked", true)
  })

  it("stays unticked on Public when the owner had unticked it", async () => {
    const { user, review } = await openReviewOf(samplePost())
    await user.click(instagramTick(review))
    await user.click(privacyChoice(review, "Private"))
    await user.click(privacyChoice(review, "Public"))
    expect(instagramTick(review)).toHaveProperty("checked", false)
  })

  it("starts unticked, with the reason, on a post saved as Private", async () => {
    const { review } = await openReviewOf(samplePost({ privacy: "private" }))
    expect(instagramTick(review)).toHaveProperty("checked", false)
    expect(youTubeTick(review)).toHaveProperty("checked", true)
    expect(
      within(review).getByText(/^Instagram posts are always public, so/)
    ).toBeTruthy()
  })

  it("can't be changed once YouTube has the video, and Instagram keeps its tick", async () => {
    const { api, user, review } = await openReviewOf(
      samplePost({
        accounts: [
          youTubePostAccount({
            delivery_status: "posted",
            address: "https://www.youtube.com/shorts/abcDEF12345",
          }),
          instagramPostAccount(),
        ],
      })
    )
    for (const name of ["Public", "Unlisted", "Private"])
      expect(privacyChoice(review, name)).toHaveProperty("disabled", true)
    expect(privacyChoice(review, "Public")).toHaveProperty("checked", true)
    await user.click(privacyChoice(review, "Private"))
    expect(instagramTick(review)).toHaveProperty("checked", true)
    expect(api.edits).toEqual([])
    expect(
      within(review).getByRole("textbox", { name: "Description" })
    ).toHaveProperty("disabled", false)
  })

  it("keeps the owner's ticks when the post is read again", async () => {
    const { api, user, review, queryClient } = await openReviewOf(
      samplePost({ privacy: "private" })
    )
    await user.click(instagramTick(review))
    await user.click(youTubeTick(review))
    api.post = samplePost({ privacy: "private", title: "Read again" })
    await act(() =>
      queryClient.invalidateQueries({ queryKey: postQueryKey(VIDEO_ID) })
    )
    await waitFor(() =>
      expect(screen.getByRole("textbox", { name: "Title" })).toHaveProperty(
        "value",
        "Read again"
      )
    )
    expect(instagramTick(review)).toHaveProperty("checked", true)
    expect(youTubeTick(review)).toHaveProperty("checked", false)
  })
})
