import { act, screen, waitFor, within } from "@testing-library/react"
import { delay, HttpResponse } from "msw"
import { afterEach, describe, expect, it, vi } from "vitest"

import type { PostAccountOut } from "@/api/generated"
import { postQueryKey } from "@/api/postDraft"
import {
  instagramPostAccount,
  samplePost,
  youTubePostAccount,
} from "@/mocks/fixtures"
import { advance } from "@/test/fakeTime"
import { openReviewOf } from "@/test/openReview"
import {
  loginNeeded,
  OTHER_VIDEO_TOPIC,
  refusal,
  REVIEW_NAME,
  VIDEO_ID,
  VIDEO_TOPIC,
} from "@/test/servePost"

import { LOGIN_PAGE_NEVER_OPENED_AFTER_MS } from "./googleLoginTrip"
import { readKeptTicks } from "./ticksKeptDuringLogin"

const YOUTUBE_ADDRESS = "https://www.youtube.com/shorts/abcDEF12345"
const INSTAGRAM_ADDRESS = "https://www.instagram.com/reel/abc/"
const LOGIN_URL = "https://accounts.google.test/login?x=1"
const POST = { name: "Post" }
const YOUTUBE_TICK = { name: /^YouTube/ }
const INSTAGRAM_TICK = { name: /^Instagram/ }

const YOUTUBE_LOGIN_RAN_OUT = youTubePostAccount({
  connection_status: "login_ran_out",
  connection_problem: "You'll log in to Google when you press Post.",
})

afterEach(() => {
  vi.useRealTimers()
  window.sessionStorage.clear()
})

describe("the Post button", () => {
  it("saves the last change, sends what is on screen to both accounts once, then says Posting", async () => {
    const { api, user, review } = await openReviewOf(samplePost())
    const title = within(review).getByRole("textbox", { name: "Title" })
    await user.clear(title)
    await user.type(title, "My title")
    await user.dblClick(within(review).getByRole("button", POST))

    expect(await within(review).findByText("Posting to YouTube…")).toBeTruthy()
    expect(within(review).getByText("Posting to Instagram…")).toBeTruthy()
    expect(api.sent).toEqual([
      {
        title: "My title",
        description: samplePost().description,
        privacy: "public",
        accounts: [
          { platform: "youtube", account_name: "@example_channel" },
          { platform: "instagram", account_name: "@example_account" },
        ],
        board_address: window.location.origin,
      },
    ])
    expect(api.edits).toEqual([{ title: "My title" }])
    expect(title).toHaveProperty("disabled", true)
    expect(within(review).queryByRole("button", POST)).toBeNull()
  })

  it("sends only to the ticked account, and leaves the other to be posted to later", async () => {
    const { api, user, review } = await openReviewOf(samplePost())
    await user.click(within(review).getByRole("checkbox", INSTAGRAM_TICK))
    await user.click(within(review).getByRole("button", POST))

    expect(await within(review).findByText("Posting to YouTube…")).toBeTruthy()
    expect(api.sent).toMatchObject([
      { accounts: [{ platform: "youtube", account_name: "@example_channel" }] },
    ])
    expect(within(review).getByRole("checkbox", INSTAGRAM_TICK)).toHaveProperty(
      "checked",
      false
    )
  })

  it("shows why Simone refused, and the button can be pressed again", async () => {
    const { api, user, review } = await openReviewOf(samplePost())
    api.answerSend = () => refusal(503, "Couldn't reach Google.")
    await user.click(within(review).getByRole("button", POST))
    expect(
      await within(review).findByText("Not posted. Couldn't reach Google.")
    ).toBeTruthy()
    await waitFor(() =>
      expect(within(review).getByRole("button", POST)).toHaveProperty(
        "disabled",
        false
      )
    )
  })

  it("says nothing failed when no answer came but the posting had started", async () => {
    const { api, user, review } = await openReviewOf(samplePost())
    api.answerSend = () => {
      api.post = samplePost({
        accounts: [
          youTubePostAccount({ delivery_status: "posting" }),
          instagramPostAccount({ delivery_status: "posting" }),
        ],
      })
      return HttpResponse.error()
    }
    await user.click(within(review).getByRole("button", POST))
    expect(await within(review).findByText("Posting to YouTube…")).toBeTruthy()
    expect(within(review).queryByRole("alert")).toBeNull()
  })

  it("doesn't post when the last change couldn't be saved", async () => {
    const { api, user, review } = await openReviewOf(samplePost())
    api.answerEdit = () => refusal(503, "The database is down.")
    await user.type(within(review).getByRole("textbox", { name: "Title" }), "!")
    await user.click(within(review).getByRole("button", POST))
    expect(
      await within(review).findByText(
        "Not posted. Your changes couldn't be saved, so nothing was posted."
      )
    ).toBeTruthy()
    expect(api.sent).toEqual([])
  })
})

describe("when Post is off", () => {
  it("is off with nothing ticked, and says so", async () => {
    const { user, review } = await openReviewOf(samplePost())
    await user.click(within(review).getByRole("checkbox", YOUTUBE_TICK))
    await user.click(within(review).getByRole("checkbox", INSTAGRAM_TICK))
    expect(within(review).getByRole("button", POST)).toHaveProperty(
      "disabled",
      true
    )
    expect(
      within(review).getByText("Tick at least one account to post.")
    ).toBeTruthy()
  })

  it.each([
    {
      why: "isn't connected",
      instagram: {
        account_name: null,
        connection_status: "not_connected",
        connection_problem: "Add INSTAGRAM_ACCESS_TOKEN to .env.",
      },
    },
    {
      why: "can't get this video",
      instagram: { cannot_post_reason: "The file is gone" },
    },
  ] satisfies { why: string; instagram: Partial<PostAccountOut> }[])(
    "doesn't ask for a tick while YouTube is posting and Instagram $why",
    async ({ instagram }) => {
      const { review } = await openReviewOf(
        samplePost({
          accounts: [
            youTubePostAccount({ delivery_status: "posting" }),
            instagramPostAccount(instagram),
          ],
        })
      )
      expect(within(review).getByText("Posting to YouTube…")).toBeTruthy()
      expect(
        within(review).queryByText("Tick at least one account to post.")
      ).toBeNull()
    }
  )

  it("needs a title for YouTube, but not for Instagram alone", async () => {
    const { api, user, review } = await openReviewOf(samplePost())
    await user.clear(within(review).getByRole("textbox", { name: "Title" }))
    const post = within(review).getByRole("button", POST)
    expect(post).toHaveProperty("disabled", true)
    expect(within(review).getByText("The title can't be empty.")).toBeTruthy()

    await user.click(within(review).getByRole("checkbox", YOUTUBE_TICK))
    expect(post).toHaveProperty("disabled", false)
    expect(within(review).queryByText("The title can't be empty.")).toBeNull()

    await user.click(post)
    await within(review).findByText("Posting to Instagram…")
    expect(api.sent).toMatchObject([
      { title: "", accounts: [{ platform: "instagram" }] },
    ])
    expect(api.edits).toEqual([])
  })

  it("follows the ticks for the longest description, which still saves by itself", async () => {
    const { api, user, review } = await openReviewOf(
      samplePost({ description: "a".repeat(2200) })
    )
    const post = within(review).getByRole("button", POST)
    expect(within(review).getByText("2,200 / 2,200")).toBeTruthy()
    expect(post).toHaveProperty("disabled", false)

    await user.type(
      within(review).getByRole("textbox", { name: "Description" }),
      "b"
    )
    await user.tab()
    await within(review).findByText("Saved")
    expect(api.edits).toHaveLength(1)
    const count = within(review).getByText("2,201 / 2,200")
    expect(count.className).toContain("text-failed-ink")
    expect(post).toHaveProperty("disabled", true)
    expect(within(review).queryByRole("alert")).toBeNull()
    expect(
      within(review).getByText(
        "For Instagram, the description can be at most 2,200 characters. Shorten it, or untick Instagram."
      )
    ).toBeTruthy()

    await user.click(within(review).getByRole("checkbox", INSTAGRAM_TICK))
    expect(within(review).getByText("2,201 / 5,000")).toBeTruthy()
    expect(post).toHaveProperty("disabled", false)
  })

  it("counts the credits line towards Instagram's limit, even when nothing was edited", async () => {
    const { review } = await openReviewOf(
      samplePost({ description: "a".repeat(2195), credits_line: "Photos" })
    )
    expect(within(review).getByText("2,203 / 2,200")).toBeTruthy()
    expect(within(review).getByRole("button", POST)).toHaveProperty(
      "disabled",
      true
    )
    expect(
      within(review).getByText(
        "For Instagram, the description and the credits line under it can be at most 2,200 characters together. Shorten it, or untick Instagram."
      )
    ).toBeTruthy()
  })
})

describe("after posting", () => {
  it("shows both links and nothing left to press once both have the video", async () => {
    const { review } = await openReviewOf(
      samplePost({
        accounts: [
          youTubePostAccount({
            delivery_status: "posted",
            address: YOUTUBE_ADDRESS,
          }),
          instagramPostAccount({
            delivery_status: "posted",
            address: INSTAGRAM_ADDRESS,
          }),
        ],
      })
    )
    expect(
      within(review).getByRole("link", { name: /^YouTube/ })
    ).toHaveProperty("href", YOUTUBE_ADDRESS)
    expect(
      within(review).getByRole("link", { name: /^Instagram/ })
    ).toHaveProperty("href", INSTAGRAM_ADDRESS)
    expect(within(review).queryByRole("checkbox")).toBeNull()
    expect(within(review).queryByRole("button", POST)).toBeNull()
    expect(
      within(review).queryByRole("button", { name: "Write again" })
    ).toBeNull()
    expect(
      within(review).getByRole("textbox", { name: "Title" })
    ).toHaveProperty("disabled", true)
  })

  it("keeps the link of the one that worked beside the reason of the one that didn't, and sends only the rest", async () => {
    const { api, user, review } = await openReviewOf(
      samplePost({
        accounts: [
          youTubePostAccount({
            delivery_status: "posted",
            address: YOUTUBE_ADDRESS,
          }),
          instagramPostAccount({
            delivery_status: "failed",
            failure_reason: "Instagram didn't accept the video.",
          }),
        ],
      })
    )
    expect(within(review).getByRole("link", { name: /YouTube/ })).toBeTruthy()
    expect(
      within(review).getByText(
        "Not posted to Instagram. Instagram didn't accept the video."
      )
    ).toBeTruthy()
    // The text can still be changed for the account that is left, but not written again.
    expect(
      within(review).getByRole("textbox", { name: "Description" })
    ).toHaveProperty("disabled", false)
    expect(
      within(review).getByText(
        "YouTube already has the video. Changes here only reach Instagram."
      )
    ).toBeTruthy()
    expect(
      within(review).queryByRole("button", { name: "Write again" })
    ).toBeNull()

    await user.click(within(review).getByRole("button", POST))
    await within(review).findByText("Posting to Instagram…")
    expect(api.sent).toMatchObject([
      {
        accounts: [{ platform: "instagram", account_name: "@example_account" }],
      },
    ])
  })

  it("unticks YouTube when the video may already be there, even though the owner had ticked it", async () => {
    const reason =
      "The connection to YouTube was lost. Check your channel before posting again: the video may already be there."
    const maybeOnYouTube = youTubePostAccount({
      delivery_status: "failed",
      failure_reason: reason,
      may_already_be_posted: true,
    })
    const { api, user, review } = await openReviewOf(
      samplePost({ accounts: [maybeOnYouTube, instagramPostAccount()] })
    )
    const youTube = within(review).getByRole("checkbox", YOUTUBE_TICK)
    expect(youTube).toHaveProperty("checked", false)
    expect(
      within(review).getByText(`Not posted to YouTube. ${reason}`)
    ).toBeTruthy()

    // The owner has looked and ticks it; the next try ends the same way.
    await user.click(youTube)
    expect(youTube).toHaveProperty("checked", true)
    api.answerSend = () => {
      api.post = samplePost({
        accounts: [
          maybeOnYouTube,
          instagramPostAccount({
            delivery_status: "failed",
            failure_reason: "No.",
          }),
        ],
      })
      return HttpResponse.json({ outcome: "posting", login_url: null })
    }
    await user.click(within(review).getByRole("button", POST))
    await within(review).findByText("Not posted to Instagram. No.")
    await waitFor(() =>
      expect(within(review).getByRole("checkbox", YOUTUBE_TICK)).toHaveProperty(
        "checked",
        false
      )
    )
    api.answerSend = () => undefined
    await user.click(within(review).getByRole("button", POST))
    await within(review).findByText("Posting to Instagram…")
    expect(api.sent[1]).toMatchObject({
      accounts: [{ platform: "instagram" }],
    })
  })
})

describe("a YouTube video that may already be there", () => {
  it("comes back unticked with the warning after a new try failed cleanly", async () => {
    const lost =
      "The connection to YouTube was lost. Check your channel before posting again: the video may already be there."
    const notSentThisTime =
      "Couldn't reach YouTube. The video wasn't sent. Try again. An earlier try may have worked. Check your channel before posting again: the video may already be there."
    const unsure = youTubePostAccount({
      delivery_status: "failed",
      failure_reason: lost,
      may_already_be_posted: true,
    })
    const onInstagram = instagramPostAccount({
      delivery_status: "posted",
      address: INSTAGRAM_ADDRESS,
    })
    const { api, user, review, queryClient } = await openReviewOf(
      samplePost({ accounts: [unsure, onInstagram] })
    )
    await user.click(within(review).getByRole("checkbox", YOUTUBE_TICK))
    await user.click(within(review).getByRole("button", POST))
    await within(review).findByText("Posting to YouTube…")

    api.post = samplePost({
      accounts: [{ ...unsure, failure_reason: notSentThisTime }, onInstagram],
    })
    await act(() =>
      queryClient.invalidateQueries({ queryKey: postQueryKey(VIDEO_ID) })
    )
    await within(review).findByText(`Not posted to YouTube. ${notSentThisTime}`)
    expect(within(review).getByRole("checkbox", YOUTUBE_TICK)).toHaveProperty(
      "checked",
      false
    )

    await user.click(
      within(review).getByRole("button", { name: "Back to the topic" })
    )
    const topic = await screen.findByRole("dialog", { name: VIDEO_TOPIC })
    await user.click(
      await within(topic).findByRole("button", { name: "Publish" })
    )
    const reopened = await screen.findByRole("dialog", { name: REVIEW_NAME })
    expect(
      await within(reopened).findByRole("checkbox", YOUTUBE_TICK)
    ).toHaveProperty("checked", false)
    expect(
      within(reopened).getByText(`Not posted to YouTube. ${notSentThisTime}`)
    ).toBeTruthy()
  })
})

describe("Post when the YouTube login ran out", () => {
  const post = samplePost({
    accounts: [YOUTUBE_LOGIN_RAN_OUT, instagramPostAccount()],
  })

  it("goes to the address Simone gave, once, keeping the owner's ticks", async () => {
    const sendTabTo = vi.fn()
    const { api, user, review } = await openReviewOf(post, { sendTabTo })
    api.answerSend = () => loginNeeded(LOGIN_URL)
    expect(
      within(review).getByText("You'll log in to Google when you press Post.")
    ).toBeTruthy()
    await user.click(within(review).getByRole("checkbox", INSTAGRAM_TICK))
    await user.click(within(review).getByRole("button", POST))

    await waitFor(() => expect(sendTabTo).toHaveBeenCalledWith(LOGIN_URL))
    expect(api.sent).toHaveLength(1)
    expect(api.openedBriefIds).toHaveLength(1) // Publish wasn't pressed again
    expect(readKeptTicks(VIDEO_ID).instagram?.ticked).toBe(false)
    // The tab is on its way, so the button stays off.
    expect(within(review).getByRole("button", POST)).toHaveProperty(
      "disabled",
      true
    )
  })

  it.each([["javascript:alert(1)"], [null]])(
    "doesn't open %s, and says so",
    async (address) => {
      const sendTabTo = vi.fn()
      const { api, user, review } = await openReviewOf(post, { sendTabTo })
      api.answerSend = () => loginNeeded(address)
      await user.click(within(review).getByRole("button", POST))
      expect(
        await within(review).findByText(
          "Not posted. Simone gave an address that isn't a web address, so the login wasn't opened. Try again."
        )
      ).toBeTruthy()
      expect(sendTabTo).not.toHaveBeenCalled()
    }
  )

  it("stays when the owner closed the panel meanwhile, and says so on the video's panel", async () => {
    const sendTabTo = vi.fn()
    const { api, user, review } = await openReviewOf(post, { sendTabTo })
    api.answerSend = async () => {
      await delay(200)
      return loginNeeded(LOGIN_URL)
    }
    await user.click(within(review).getByRole("button", POST))
    await user.keyboard("{Escape}")
    await act(async () => {
      await delay(400)
    })
    expect(sendTabTo).not.toHaveBeenCalled()

    await user.click(
      await screen.findByRole("button", { name: new RegExp(VIDEO_TOPIC) })
    )
    const topic = await screen.findByRole("dialog", { name: VIDEO_TOPIC })
    expect(
      await within(topic).findByText(
        "Nothing was posted. Simone needs you to log in to Google again: press Publish, then Post."
      )
    ).toBeTruthy()
  })

  it("stays when the owner went back to the topic meanwhile", async () => {
    const sendTabTo = vi.fn()
    const { api, user, review } = await openReviewOf(post, { sendTabTo })
    api.answerSend = async () => {
      await delay(200)
      return loginNeeded(LOGIN_URL)
    }
    await user.click(within(review).getByRole("button", POST))
    await user.click(
      within(review).getByRole("button", { name: "Back to the topic" })
    )
    await act(async () => {
      await delay(400)
    })
    expect(sendTabTo).not.toHaveBeenCalled()
  })

  it("stays when the owner is reviewing another video's post meanwhile", async () => {
    const sendTabTo = vi.fn()
    const { api, user, review } = await openReviewOf(post, {
      sendTabTo,
      withOtherVideo: true,
    })
    api.answerSend = async () => {
      await delay(500)
      return loginNeeded(LOGIN_URL)
    }
    await user.click(within(review).getByRole("button", POST))
    await user.keyboard("{Escape}")
    await user.click(
      await screen.findByRole("button", { name: new RegExp(OTHER_VIDEO_TOPIC) })
    )
    const other = await screen.findByRole("dialog", { name: OTHER_VIDEO_TOPIC })
    await user.click(
      await within(other).findByRole("button", { name: "Publish" })
    )
    await screen.findByRole("dialog", { name: REVIEW_NAME })
    expect(api.sent).toHaveLength(1)
    await act(async () => {
      await delay(700)
    })
    expect(sendTabTo).not.toHaveBeenCalled()
    expect(screen.getByRole("dialog", { name: REVIEW_NAME })).toBeTruthy()
  })

  it("turns Post on again when Google's page never opened", async () => {
    const sendTabTo = vi.fn() // leaves the page where it is, as a stopped trip does
    const { api, review } = await openReviewOf(post, { sendTabTo })
    api.answerSend = () => loginNeeded(LOGIN_URL)
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] })
    await act(async () => {
      within(review).getByRole("button", POST).click()
    })
    await advance(100)
    expect(sendTabTo).toHaveBeenCalledWith(LOGIN_URL)
    await advance(LOGIN_PAGE_NEVER_OPENED_AFTER_MS)
    vi.useRealTimers()

    expect(
      await within(review).findByText(
        "Not posted. Google's login didn't open. Press Post to try again."
      )
    ).toBeTruthy()
    expect(within(review).getByRole("button", POST)).toHaveProperty(
      "disabled",
      false
    )
  }, 30_000)

  it("turns Post on again when the browser's Back button shows the page from its memory", async () => {
    const sendTabTo = vi.fn()
    const { api, user, review } = await openReviewOf(post, { sendTabTo })
    api.answerSend = () => loginNeeded(LOGIN_URL)
    await user.click(within(review).getByRole("button", POST))
    await waitFor(() => expect(sendTabTo).toHaveBeenCalled())
    act(() => {
      window.dispatchEvent(
        new PageTransitionEvent("pageshow", { persisted: true })
      )
    })
    await waitFor(() =>
      expect(within(review).getByRole("button", POST)).toHaveProperty(
        "disabled",
        false
      )
    )
    expect(within(review).queryByRole("alert")).toBeNull()
  })
})
