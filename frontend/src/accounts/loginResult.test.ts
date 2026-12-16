import { describe, expect, it } from "vitest"

import { loginSentenceFor, readLoginResult } from "./loginResult"

describe("loginSentenceFor", () => {
  it.each([
    ["connected", "Connected."],
    ["cancelled", "Login cancelled"],
    ["permission_missing", "Simone needs both boxes ticked. Log in again."],
    [
      "no_long_lived_login",
      "Google didn't give Simone a long-lived login. Log in again.",
    ],
    [
      "no_channel",
      "That Google account has no YouTube channel. Log in with one that does.",
    ],
    ["keys_refused", "Google didn't accept the YouTube keys in .env"],
    [
      "google_unreachable",
      "Couldn't reach Google. Check your internet and try again.",
    ],
    ["google_refused", "The login didn't work. Try again."],
  ])("turns %s into its plain sentence", (result, sentence) => {
    expect(loginSentenceFor(result)).toBe(sentence)
  })

  it("says nothing for other_channel, which the row already says", () => {
    expect(loginSentenceFor("other_channel")).toBeNull()
  })

  it("says nothing for any other word, never echoing it", () => {
    for (const result of ["", "something_new", "<b>hi</b>", "Connected"]) {
      expect(loginSentenceFor(result)).toBeNull()
    }
  })
})

describe("readLoginResult", () => {
  it("reads the login word from the address", () => {
    expect(readLoginResult("?page=connected-accounts&login=cancelled")).toBe(
      "cancelled"
    )
  })

  it("is null when the address has none", () => {
    expect(readLoginResult("?page=connected-accounts")).toBeNull()
    expect(readLoginResult("")).toBeNull()
  })
})
