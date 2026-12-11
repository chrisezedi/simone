import { describe, expect, it } from "vitest"

import { scriptParagraphs } from "./BriefDetail"

describe("scriptParagraphs", () => {
  it("joins a sentence that runs over two frames", () => {
    expect(
      scriptParagraphs([
        "Water can be used right at the data center for cooling,",
        "and at the power plants that make its electricity.",
      ])
    ).toEqual([
      "Water can be used right at the data center for cooling, and at the power plants that make its electricity.",
    ])
  })

  it("starts a new paragraph every three sentences, only where a sentence ends", () => {
    expect(
      scriptParagraphs(["One.", "Two?", "Three, and", "more!", "Four.", ""])
    ).toEqual(["One. Two? Three, and more!", "Four."])
  })
})
