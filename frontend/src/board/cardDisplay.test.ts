import { describe, expect, it } from "vitest"

import { runningCard } from "@/mocks/fixtures"

import {
  badgeText,
  boardSummary,
  cardLabel,
  columnFor,
  displayFor,
  isCardColumn,
  isCardState,
} from "./cardDisplay"

describe("isCardState", () => {
  it("knows every state the API lists", () => {
    for (const state of [
      "running",
      "failed_checks",
      "couldnt_finish",
      "ready",
    ]) {
      expect(isCardState(state)).toBe(true)
    }
  })

  it("rejects anything else, including inherited object keys", () => {
    for (const state of ["scripting", "", "toString", "constructor", "READY"]) {
      expect(isCardState(state)).toBe(false)
    }
  })
})

describe("isCardColumn and columnFor", () => {
  it("knows both columns", () => {
    expect(isCardColumn("researching")).toBe(true)
    expect(isCardColumn("brief_ready")).toBe(true)
  })

  it("puts an unknown column in Researching", () => {
    expect(isCardColumn("scriptwriting")).toBe(false)
    expect(columnFor("scriptwriting", "ready")).toBe("researching")
  })

  it("puts an unknown state in Researching even when its column says Brief ready", () => {
    expect(columnFor("brief_ready", "scripting")).toBe("researching")
  })
})

describe("displayFor", () => {
  it("maps each state to its colour, icon and word", () => {
    expect(displayFor("running")).toMatchObject({
      tone: "orange",
      icon: "spinner",
    })
    expect(displayFor("failed_checks")).toMatchObject({
      tone: "red",
      icon: "cross",
      word: "Failed checks",
    })
    expect(displayFor("couldnt_finish")).toMatchObject({
      tone: "grey",
      icon: "warning",
      word: "Couldn't finish",
    })
    expect(displayFor("ready")).toMatchObject({
      tone: "green",
      icon: "check",
      word: "Ready",
    })
  })

  it("falls back to Unknown status for a state it doesn't know", () => {
    expect(displayFor("scripting")).toMatchObject({
      tone: "grey",
      icon: "question",
      word: "Unknown status",
    })
  })
})

describe("badgeText", () => {
  it("says the step while running", () => {
    expect(badgeText(runningCard(3))).toBe("Step 3 of 8: Extracting claims")
  })

  it("says Waiting to start while running with no step yet", () => {
    expect(badgeText(runningCard(null))).toBe("Waiting to start")
  })
})

describe("cardLabel", () => {
  it("names the topic, the state and the step for screen readers", () => {
    expect(cardLabel("Tides", runningCard(3))).toBe(
      "Tides: running, step 3 of 8, Extracting claims"
    )
    expect(cardLabel("Tides", runningCard(null))).toBe(
      "Tides: running, waiting to start"
    )
    expect(cardLabel("Tides", { state: "ready", step: null })).toBe(
      "Tides: ready"
    )
    expect(cardLabel("Tides", { state: "scripting", step: null })).toBe(
      "Tides: unknown status"
    )
  })
})

describe("boardSummary", () => {
  it("says what's on the board in plain words, plural only when needed", () => {
    expect(boardSummary(2, 1)).toBe("2 researching, 1 brief ready")
    expect(boardSummary(1, 3)).toBe("1 researching, 3 briefs ready")
    expect(boardSummary(4, 0)).toBe("4 researching, 0 briefs ready")
    expect(boardSummary(0, 0)).toBe("Nothing on the board yet")
  })
})
