import { describe, expect, it } from "vitest"

import {
  DESCRIPTION_LIMIT,
  TITLE_LIMIT,
  descriptionCount,
  descriptionProblem,
  titleProblem,
} from "./postFieldRules"

describe("the title", () => {
  it("is fine up to 100 characters", () => {
    expect(titleProblem("a".repeat(TITLE_LIMIT))).toBeNull()
  })

  it("can't be empty, only spaces, longer than 100 characters, or hold < or >", () => {
    expect(titleProblem("")).toBe("The title can't be empty.")
    expect(titleProblem("   ")).toBe("The title can't be empty.")
    expect(titleProblem("a".repeat(TITLE_LIMIT + 1))).toBe(
      "The title can be at most 100 characters."
    )
    expect(titleProblem("a < b")).toBe("The title can't contain < or >.")
    expect(titleProblem("a > b")).toBe("The title can't contain < or >.")
  })

  it("counts characters the way Simone does, one for each emoji", () => {
    expect(titleProblem("😀".repeat(TITLE_LIMIT))).toBeNull()
  })
})

describe("the description", () => {
  it("counts the credits line and the blank line above it", () => {
    expect(descriptionCount("abc", null)).toBe(3)
    expect(descriptionCount("abc", "Photos. Licences: x")).toBe(3 + 2 + 19)
  })

  it("may fill the limit exactly, with or without a credits line", () => {
    expect(descriptionProblem("a".repeat(DESCRIPTION_LIMIT), null)).toBeNull()
    expect(
      descriptionProblem("a".repeat(DESCRIPTION_LIMIT - 2 - 10), "x".repeat(10))
    ).toBeNull()
  })

  it("says why when it is too long, naming the credits line when there is one", () => {
    expect(descriptionProblem("a".repeat(DESCRIPTION_LIMIT + 1), null)).toBe(
      "The description can be at most 5,000 characters."
    )
    expect(
      descriptionProblem("a".repeat(DESCRIPTION_LIMIT - 11), "x".repeat(10))
    ).toBe(
      "The description and the credits line under it can be at most 5,000 characters together."
    )
  })

  it("can be empty, but not hold < or >", () => {
    expect(descriptionProblem("", null)).toBeNull()
    expect(descriptionProblem("1 < 2", null)).toBe(
      "The description can't contain < or >."
    )
  })
})
