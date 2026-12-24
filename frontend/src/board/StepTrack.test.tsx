import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"

import { runningCard } from "@/mocks/fixtures"

import { StepTrack } from "./StepTrack"

function segments(): HTMLElement[] {
  return Array.from(screen.getByTestId("step-track").children).filter(
    (child): child is HTMLElement => child instanceof HTMLElement
  )
}

describe("StepTrack", () => {
  it("has one segment per step, filled up to and including the current one", () => {
    render(<StepTrack step={runningCard(3).step} />)
    const classes = segments().map((segment) => segment.className)
    expect(classes).toHaveLength(10)
    expect(classes.filter((c) => /\bbg-running-done\b/.test(c))).toHaveLength(2)
    expect(classes[2]?.split(/\s+/)).toContain("bg-running")
    expect(classes.filter((c) => /\bbg-running-track\b/.test(c))).toHaveLength(
      7
    )
  })

  it("is empty while waiting to start", () => {
    render(<StepTrack step={null} />)
    const classes = segments().map((segment) => segment.className)
    expect(classes).toHaveLength(10)
    expect(classes.every((c) => /\bbg-running-track\b/.test(c))).toBe(true)
  })

  it("is hidden from screen readers and only animates for viewers who allow motion", () => {
    render(<StepTrack step={runningCard(3).step} />)
    expect(screen.getByTestId("step-track").getAttribute("aria-hidden")).toBe(
      "true"
    )
    for (const segment of segments()) {
      const classes = segment.className.split(/\s+/)
      expect(classes).toContain("motion-safe:transition-colors")
      expect(classes).not.toContain("transition-colors")
    }
  })
})
