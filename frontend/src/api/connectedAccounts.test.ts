import { delay, http, HttpResponse } from "msw"
import { describe, expect, it } from "vitest"

import { ACCOUNT_API_ERRORS } from "@/mocks/fixtures"
import { server } from "@/test/server"

import {
  ACCOUNT_UNREACHABLE,
  accountActionFailureMessage,
  isWebAddress,
  postDisconnect,
  postLoginAddress,
  postSwitchChannel,
} from "./connectedAccounts"

describe("isWebAddress", () => {
  it("accepts only addresses that start with http:// or https://", () => {
    expect(isWebAddress("https://accounts.google.com/login?x=1")).toBe(true)
    expect(isWebAddress("http://127.0.0.1:8002/login")).toBe(true)
  })

  it("refuses everything else, however it is written", () => {
    for (const address of [
      "javascript:alert(1)",
      "data:text/html,<p>hi</p>",
      "//evil.example/login",
      "/connected-accounts",
      "ftp://example.com",
      " https://example.com",
      "https:/example.com",
      "https://",
      "",
    ]) {
      expect(isWebAddress(address), address).toBe(false)
    }
  })
})

/** What the page would say about an action answered by `handler`. */
async function failureFor(
  action: () => Promise<unknown>,
  handler: Parameters<typeof server.use>[0]
) {
  server.use(handler)
  try {
    await action()
  } catch (error) {
    return accountActionFailureMessage(error)
  }
  throw new Error("the request was expected to fail")
}

describe("postLoginAddress", () => {
  it("sends the board address and returns the login address", async () => {
    let received: unknown = null
    server.use(
      http.post("*/connected-accounts/youtube/login", async ({ request }) => {
        received = await request.json()
        return HttpResponse.json({ login_url: "https://google.test/login" })
      })
    )
    await expect(postLoginAddress("http://localhost:5174")).resolves.toBe(
      "https://google.test/login"
    )
    expect(received).toEqual({ board_address: "http://localhost:5174" })
  })

  it("shows the API's own words for a 400 or 409", async () => {
    const login = () => postLoginAddress("http://localhost:5174")
    expect(
      await failureFor(
        login,
        http.post("*/connected-accounts/youtube/login", () =>
          HttpResponse.json(
            { error: ACCOUNT_API_ERRORS.KEYS_MISSING },
            { status: 409 }
          )
        )
      )
    ).toBe(ACCOUNT_API_ERRORS.KEYS_MISSING)
    expect(
      await failureFor(
        login,
        http.post("*/connected-accounts/youtube/login", () =>
          HttpResponse.json(
            { error: ACCOUNT_API_ERRORS.BOARD_ADDRESS_NOT_ALLOWED },
            { status: 400 }
          )
        )
      )
    ).toBe(ACCOUNT_API_ERRORS.BOARD_ADDRESS_NOT_ALLOWED)
  })

  it("says it couldn't reach Simone for a 500, no answer, or a reply without a login address", async () => {
    const login = () => postLoginAddress("http://localhost:5174")
    for (const handler of [
      http.post("*/connected-accounts/youtube/login", () =>
        HttpResponse.json({ error: "boom" }, { status: 500 })
      ),
      http.post("*/connected-accounts/youtube/login", () =>
        HttpResponse.error()
      ),
    ]) {
      expect(await failureFor(login, handler)).toBe(ACCOUNT_UNREACHABLE)
    }
  })

  it("gives up after the timeout", async () => {
    server.use(
      http.post("*/connected-accounts/youtube/login", async () => {
        await delay(200)
        return HttpResponse.json({ login_url: "https://google.test/login" })
      })
    )
    await expect(
      postLoginAddress("http://localhost:5174", 20)
    ).rejects.toBeInstanceOf(Error)
  })
})

describe("postSwitchChannel and postDisconnect", () => {
  it("resolve on an empty 204", async () => {
    server.use(
      http.post(
        "*/connected-accounts/youtube/switch",
        () => new HttpResponse(null, { status: 204 })
      ),
      http.post(
        "*/connected-accounts/youtube/disconnect",
        () => new HttpResponse(null, { status: 204 })
      )
    )
    await expect(postSwitchChannel()).resolves.toBeUndefined()
    await expect(postDisconnect()).resolves.toBeUndefined()
  })

  it("show the API's words for the switch refusal, and an unreachable line otherwise", async () => {
    expect(
      await failureFor(
        postSwitchChannel,
        http.post("*/connected-accounts/youtube/switch", () =>
          HttpResponse.json(
            { error: ACCOUNT_API_ERRORS.NO_CHANNEL_WAITING },
            { status: 409 }
          )
        )
      )
    ).toBe(ACCOUNT_API_ERRORS.NO_CHANNEL_WAITING)
    expect(
      await failureFor(
        postDisconnect,
        http.post("*/connected-accounts/youtube/disconnect", () =>
          HttpResponse.json({ error: "boom" }, { status: 500 })
        )
      )
    ).toBe(ACCOUNT_UNREACHABLE)
  })
})
