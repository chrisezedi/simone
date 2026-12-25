import { afterEach, describe, expect, it, vi } from "vitest"

import {
  forgetKeptTicks,
  keepTicksDuringLogin,
  readKeptTicks,
} from "./ticksKeptDuringLogin"

const KEY = "simone:ticks-during-login:b_1"
const INSTAGRAM_UNTICKED = { instagram: { ticked: false, sawWarning: false } }

afterEach(() => {
  vi.restoreAllMocks()
  window.sessionStorage.clear()
})

describe("the ticks kept during the trip to Google", () => {
  it("come back for the same video only, until they are forgotten", () => {
    const ticks = { instagram: { ticked: true, sawWarning: false } }
    keepTicksDuringLogin("b_1", ticks)
    expect(readKeptTicks("b_1")).toEqual(ticks)
    expect(readKeptTicks("b_2")).toEqual(INSTAGRAM_UNTICKED)
    forgetKeptTicks("b_1")
    expect(readKeptTicks("b_1")).toEqual(INSTAGRAM_UNTICKED)
  })

  it.each([
    "not json",
    "null",
    "[]",
    '"youtube"',
    '{"instagram":true}',
    '{"instagram":{"ticked":"yes","sawWarning":false}}',
    '{"facebook":{"ticked":true,"sawWarning":false}}',
  ])("leave Instagram unticked when storage holds %s", (stored) => {
    window.sessionStorage.setItem(KEY, stored)
    expect(readKeptTicks("b_1")).toEqual(INSTAGRAM_UNTICKED)
  })

  it("leave Instagram unticked, not an older trip's ticks, when storage is refused", () => {
    keepTicksDuringLogin("b_1", {})
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("full", "QuotaExceededError")
    })
    keepTicksDuringLogin("b_1", {})
    expect(readKeptTicks("b_1")).toEqual(INSTAGRAM_UNTICKED)
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new DOMException("denied", "SecurityError")
    })
    expect(readKeptTicks("b_1")).toEqual(INSTAGRAM_UNTICKED)
  })
})
