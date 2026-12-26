import { act, render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"

import { ColorThemeButton } from "./ColorThemeButton"

const htmlElement = document.documentElement

afterEach(() => {
  htmlElement.classList.remove("dark")
  window.localStorage.clear()
  vi.restoreAllMocks()
})

/** A computer whose light or dark setting the test can change while the board is open. */
function pretendComputerSetting() {
  const setting = Object.assign(window.matchMedia("(pretend)"), {
    matches: false,
  })
  vi.spyOn(window, "matchMedia").mockReturnValue(setting)
  return {
    changeToDark: () =>
      act(() => {
        setting.matches = true
        setting.dispatchEvent(new Event("change"))
      }),
  }
}

describe("light and dark mode", () => {
  it("switches to dark and back, and remembers the choice", async () => {
    render(<ColorThemeButton />)
    const user = userEvent.setup()
    await user.click(screen.getByRole("button", { name: "Use dark mode" }))
    expect(htmlElement.classList.contains("dark")).toBe(true)
    expect(window.localStorage.getItem("simone-color-theme")).toBe("dark")

    await user.click(screen.getByRole("button", { name: "Use light mode" }))
    expect(htmlElement.classList.contains("dark")).toBe(false)
    expect(window.localStorage.getItem("simone-color-theme")).toBe("light")
  })

  it("starts from the theme already on the page", () => {
    htmlElement.classList.add("dark")
    render(<ColorThemeButton />)
    expect(screen.getByRole("button", { name: "Use light mode" })).toBeTruthy()
  })

  it("follows the computer's setting until the owner picks a theme", () => {
    const computer = pretendComputerSetting()
    render(<ColorThemeButton />)
    computer.changeToDark()
    expect(htmlElement.classList.contains("dark")).toBe(true)
    expect(screen.getByRole("button", { name: "Use light mode" })).toBeTruthy()
  })

  it("keeps the owner's choice when the computer's setting changes", () => {
    window.localStorage.setItem("simone-color-theme", "light")
    const computer = pretendComputerSetting()
    render(<ColorThemeButton />)
    computer.changeToDark()
    expect(htmlElement.classList.contains("dark")).toBe(false)
  })
})
