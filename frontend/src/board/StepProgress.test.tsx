import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"

import { runningCard } from "@/mocks/fixtures"

import { StepProgress } from "./StepProgress"

const SENTENCE = "Step 3 of 10: Extracting claims"

describe("StepProgress", () => {
  it("shows the step's words, how far along it is, and a bar filled that far", () => {
    render(
      <StepProgress step={runningCard(3).step} progressSentence={SENTENCE} />
    )
    expect(screen.getByText("Extracting claims")).toBeTruthy()
    expect(screen.getByText("3/10")).toBeTruthy()
    expect(screen.getByTestId("step-progress-bar").style.width).toBe("30%")
  })

  it("has an empty bar while waiting to start", () => {
    render(<StepProgress step={null} progressSentence="Waiting to start" />)
    expect(screen.getByTestId("step-progress-bar").style.width).toBe("0%")
    expect(screen.queryByText(/\/10/)).toBeNull()
  })

  it("says it once to screen readers, and only animates for viewers who allow motion", () => {
    render(
      <StepProgress step={runningCard(3).step} progressSentence={SENTENCE} />
    )
    expect(screen.getByText(SENTENCE).closest("[aria-hidden]")).toBeNull()
    expect(
      screen.getByText("Extracting claims").closest("[aria-hidden='true']")
    ).not.toBeNull()
    const classes = screen.getByTestId("step-progress-bar").className
    expect(classes).toContain("motion-safe:transition-[width]")
  })
})
