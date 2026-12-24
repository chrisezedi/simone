import { describe, expect, it } from "vitest"

import { runningCard } from "@/mocks/fixtures"

import {
  badgeText,
  boardSummary,
  type BoardCounts,
  cardLabel,
  columnFor,
  displayFor,
  hasPassedBrief,
  isActiveState,
  isCardColumn,
  isCardState,
  offersRetryResearch,
  scriptActionFor,
  stopActionFor,
  takesAResearchSlot,
  videoActionFor,
} from "./cardDisplay"

describe("isCardState", () => {
  it("knows every state the API lists", () => {
    for (const state of [
      "running",
      "failed_checks",
      "couldnt_finish",
      "ready",
      "writing_script",
      "script_failed",
      "script_ready",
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
  it("knows all three columns", () => {
    expect(isCardColumn("researching")).toBe(true)
    expect(isCardColumn("brief_ready")).toBe(true)
    expect(isCardColumn("script_ready")).toBe(true)
    expect(columnFor("script_ready", "script_ready")).toBe("script_ready")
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

  it("maps the script states to their colour, icon and words", () => {
    expect(displayFor("writing_script")).toMatchObject({
      tone: "orange",
      icon: "spinner",
      word: "Writing script…",
    })
    expect(displayFor("script_failed")).toMatchObject({
      tone: "grey",
      icon: "warning",
      word: "Couldn't write the script",
    })
    expect(displayFor("script_ready")).toMatchObject({
      tone: "green",
      icon: "check",
      word: "Script ready",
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
    expect(badgeText(runningCard(3))).toBe("Step 3 of 10: Extracting claims")
  })

  it("says Waiting to start while running with no step yet", () => {
    expect(badgeText(runningCard(null))).toBe("Waiting to start")
  })
})

describe("cardLabel", () => {
  it("names the topic, the state and the step for screen readers", () => {
    expect(cardLabel("Tides", runningCard(3))).toBe(
      "Tides: running, step 3 of 10, Extracting claims"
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

/** Board counts with every column empty, overridden by `some`. */
function counts(some: Partial<BoardCounts>): BoardCounts {
  return {
    researching: 0,
    briefsReady: 0,
    scriptsReady: 0,
    videosBeingMade: 0,
    videosReady: 0,
    published: 0,
    inIssues: 0,
    ...some,
  }
}

describe("boardSummary", () => {
  it("counts published videos and cards in Issues, only when there are some", () => {
    expect(
      boardSummary(counts({ researching: 1, published: 2, inIssues: 1 }))
    ).toBe(
      "1 researching, 0 briefs ready, 0 scripts ready, 2 published, 1 in Issues"
    )
    expect(boardSummary(counts({ inIssues: 1 }))).toBe(
      "0 researching, 0 briefs ready, 0 scripts ready, 1 in Issues"
    )
  })

  it("says what's on the board in plain words, plural only when needed", () => {
    expect(
      boardSummary(
        counts({
          researching: 2,
          briefsReady: 1,
          scriptsReady: 1,
          videosBeingMade: 0,
          videosReady: 0,
        })
      )
    ).toBe("2 researching, 1 brief ready, 1 script ready")
    expect(
      boardSummary(
        counts({
          researching: 1,
          briefsReady: 3,
          scriptsReady: 2,
          videosBeingMade: 0,
          videosReady: 0,
        })
      )
    ).toBe("1 researching, 3 briefs ready, 2 scripts ready")
    expect(
      boardSummary(
        counts({
          researching: 4,
          briefsReady: 0,
          scriptsReady: 0,
          videosBeingMade: 0,
          videosReady: 0,
        })
      )
    ).toBe("4 researching, 0 briefs ready, 0 scripts ready")
    expect(
      boardSummary(
        counts({
          researching: 0,
          briefsReady: 0,
          scriptsReady: 0,
          videosBeingMade: 0,
          videosReady: 0,
        })
      )
    ).toBe("Nothing on the board yet")
  })
})

describe("hasPassedBrief", () => {
  it("is true for a ready brief and every state after it", () => {
    for (const state of [
      "ready",
      "writing_script",
      "script_failed",
      "script_ready",
    ]) {
      expect(hasPassedBrief(state)).toBe(true)
    }
  })

  it("is false for research states and unknown ones", () => {
    for (const state of [
      "running",
      "failed_checks",
      "couldnt_finish",
      "scripting",
    ]) {
      expect(hasPassedBrief(state)).toBe(false)
    }
  })
})

describe("isActiveState", () => {
  it("is true while research runs or a script is being written", () => {
    expect(isActiveState("running")).toBe(true)
    expect(isActiveState("writing_script")).toBe(true)
  })

  it("is false once nothing is in progress", () => {
    for (const state of ["ready", "script_ready", "script_failed", "x"]) {
      expect(isActiveState(state)).toBe(false)
    }
  })
})

describe("offersRetryResearch", () => {
  it("offers Retry on a research card that didn't pass", () => {
    expect(offersRetryResearch("failed_checks")).toBe(true)
    expect(offersRetryResearch("couldnt_finish")).toBe(true)
  })

  it("offers nothing while research runs or once the brief passed", () => {
    for (const state of [
      "running",
      "ready",
      "script_failed",
      "video_failed",
      "x",
    ]) {
      expect(offersRetryResearch(state)).toBe(false)
    }
  })
})

describe("scriptActionFor", () => {
  it("offers Write script on a ready brief and Retry on a failed script", () => {
    expect(scriptActionFor("ready")).toBe("Write script")
    expect(scriptActionFor("script_failed")).toBe("Retry")
  })

  it("offers nothing in any other state", () => {
    for (const state of ["running", "writing_script", "script_ready", "x"]) {
      expect(scriptActionFor(state)).toBeNull()
    }
  })
})

describe("videos on the card", () => {
  const making = {
    state: "making_video",
    step: { number: 4, total: 7, label: "Finding pictures" },
  }

  it("knows the five video states and the Video ready column", () => {
    for (const state of [
      "waiting_for_video",
      "making_video",
      "video_failed",
      "video_ready",
      "video_missing",
    ]) {
      expect(isCardState(state)).toBe(true)
      expect(hasPassedBrief(state)).toBe(true)
    }
    expect(isCardColumn("video_ready")).toBe(true)
    expect(columnFor("video_ready", "video_ready")).toBe("video_ready")
    expect(isCardColumn("published")).toBe(true)
    expect(columnFor("published", "video_ready")).toBe("published")
    expect(isCardColumn("issues")).toBe(true)
    expect(columnFor("issues", "failed_checks")).toBe("issues")
  })

  it("polls while a video waits or is being made, but they don't take a research slot", () => {
    for (const state of ["waiting_for_video", "making_video"]) {
      expect(isActiveState(state)).toBe(true)
      expect(takesAResearchSlot(state)).toBe(false)
    }
    expect(isActiveState("video_failed")).toBe(false)
    expect(isActiveState("video_ready")).toBe(false)
    expect(takesAResearchSlot("running")).toBe(true)
    expect(takesAResearchSlot("writing_script")).toBe(true)
  })

  it("shows the video's step while it is being made", () => {
    expect(badgeText(making)).toBe("Step 4 of 7: Finding pictures")
    expect(badgeText({ state: "making_video", step: null })).toBe(
      "Making video"
    )
    expect(badgeText({ state: "waiting_for_video", step: null })).toBe(
      "Waiting for another video…"
    )
    expect(cardLabel("Pistons", making)).toBe(
      "Pistons: making the video, step 4 of 7, Finding pictures"
    )
  })

  it("names a failed or missing video", () => {
    expect(displayFor("video_failed").word).toBe("Video failed")
    expect(displayFor("video_missing").word).toBe("Video file missing")
    expect(displayFor("video_ready").word).toBe("Video ready")
  })

  it("offers Make video on a script-ready card with no video, and nothing while one is made", () => {
    expect(videoActionFor("script_ready")).toBe("Make video")
    for (const state of [
      "ready",
      "waiting_for_video",
      "making_video",
      "stopping_video",
      "video_ready",
      "video_missing",
    ]) {
      expect(videoActionFor(state)).toBeNull()
    }
  })

  it("counts videos being made and ready in the summary, only when there are some", () => {
    expect(
      boardSummary(
        counts({
          researching: 1,
          briefsReady: 0,
          scriptsReady: 2,
          videosBeingMade: 1,
          videosReady: 3,
        })
      )
    ).toBe(
      "1 researching, 0 briefs ready, 2 scripts ready, 1 video being made, 3 videos ready"
    )
    expect(
      boardSummary(
        counts({
          researching: 0,
          briefsReady: 0,
          scriptsReady: 0,
          videosBeingMade: 0,
          videosReady: 1,
        })
      )
    ).toBe("0 researching, 0 briefs ready, 0 scripts ready, 1 video ready")
    expect(
      boardSummary(
        counts({
          researching: 0,
          briefsReady: 1,
          scriptsReady: 0,
          videosBeingMade: 0,
          videosReady: 0,
        })
      )
    ).toBe("0 researching, 1 brief ready, 0 scripts ready")
  })
})

describe("stopping and retrying a video", () => {
  it("offers Stop while a video waits or is made, and nothing once Stop was pressed", () => {
    expect(stopActionFor("waiting_for_video")).toBe("Stop")
    expect(stopActionFor("making_video")).toBe("Stop")
    for (const state of ["stopping_video", "video_failed", "script_ready"]) {
      expect(stopActionFor(state)).toBeNull()
    }
  })

  it("shows Stopping… and keeps polling until the job notices", () => {
    expect(displayFor("stopping_video").word).toBe("Stopping…")
    expect(isActiveState("stopping_video")).toBe(true)
    expect(hasPassedBrief("stopping_video")).toBe(true)
    expect(cardLabel("Pistons", { state: "stopping_video", step: null })).toBe(
      "Pistons: stopping the video"
    )
  })

  it("offers Retry with the $4 it allows on a failed video", () => {
    expect(videoActionFor("video_failed")).toBe("Retry (allows $4 more)")
  })
})
