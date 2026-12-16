import { describe, expect, it } from "vitest"

import {
  getConnectedAccountsConnectedAccountsGet,
  postYoutubeDisconnectConnectedAccountsYoutubeDisconnectPost,
  postYoutubeLoginConnectedAccountsYoutubeLoginPost,
  postYoutubeSwitchConnectedAccountsYoutubeSwitchPost,
} from "@/api/generated"
import { server } from "@/test/server"

import { mockAccountsHandlers } from "./mockAccounts"

async function youtubeNow() {
  const { data } = await getConnectedAccountsConnectedAccountsGet()
  return data?.youtube
}

describe("mock mode's Connected accounts", () => {
  it.each([
    [null, "not_connected"],
    ["not_connected", "not_connected"],
    ["connected", "connected"],
    ["ran_out", "login_ran_out"],
    ["keys_missing", "keys_missing"],
    ["something_else", "not_connected"],
  ])("starts %s as the %s state", async (word, state) => {
    server.use(...mockAccountsHandlers(word, () => false))
    expect((await youtubeNow())?.state).toBe(state)
  })

  it("starts soon as a login ending soon, and other_channel with a channel waiting", async () => {
    server.use(...mockAccountsHandlers("soon", () => false))
    const soon = await youtubeNow()
    expect(soon?.state).toBe("connected")
    expect(soon?.reconnect_soon).toBe(true)

    server.use(...mockAccountsHandlers("other_channel", () => false))
    expect((await youtubeNow())?.other_channel?.handle).toBe("@second_channel")
  })

  it("answers Connect with a way back that carries the connected state and result", async () => {
    server.use(...mockAccountsHandlers(null, () => false))
    const { data } = await postYoutubeLoginConnectedAccountsYoutubeLoginPost({
      body: { board_address: "http://localhost:5173" },
    })
    expect(data?.login_url).toBe(
      "http://localhost:5173/?page=connected-accounts&mockaccount=connected&login=connected"
    )
  })

  it("Switch changes the channel, and refuses when none is waiting", async () => {
    server.use(...mockAccountsHandlers("other_channel", () => false))
    const switched = await postYoutubeSwitchConnectedAccountsYoutubeSwitchPost()
    expect(switched.response?.status).toBe(204)
    const after = await youtubeNow()
    expect(after?.channel_handle).toBe("@second_channel")
    expect(after?.other_channel).toBeNull()

    const again = await postYoutubeSwitchConnectedAccountsYoutubeSwitchPost()
    expect(again.response?.status).toBe(409)
  })

  it("Disconnect forgets the channel", async () => {
    server.use(...mockAccountsHandlers("connected", () => false))
    const done =
      await postYoutubeDisconnectConnectedAccountsYoutubeDisconnectPost()
    expect(done.response?.status).toBe(204)
    expect((await youtubeNow())?.state).toBe("not_connected")
  })

  it("is down when the mock API is down", async () => {
    server.use(...mockAccountsHandlers(null, () => true))
    expect(await youtubeNow()).toBeUndefined()
  })
})
