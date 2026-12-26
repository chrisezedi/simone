import { useEffect, useState } from "react"

/** The board's light and dark versions. The colours are in index.css (`:root` and `.dark`). */
export type ColorTheme = "light" | "dark"

/** Also read by the small script in index.html, which sets the theme before anything is drawn. */
const SAVED_THEME_KEY = "simone-color-theme"
const COMPUTER_PREFERS_DARK_QUERY = "(prefers-color-scheme: dark)"

function themeOnPage(): ColorTheme {
  return document.documentElement.classList.contains("dark") ? "dark" : "light"
}

function showTheme(theme: ColorTheme): void {
  document.documentElement.classList.toggle("dark", theme === "dark")
}

/** Whether the owner has picked a theme. Browsers may refuse storage; then nothing is saved. */
function hasSavedTheme(): boolean {
  try {
    return window.localStorage.getItem(SAVED_THEME_KEY) !== null
  } catch {
    return false
  }
}

function saveTheme(theme: ColorTheme): void {
  try {
    window.localStorage.setItem(SAVED_THEME_KEY, theme)
  } catch {
    // The theme still changes; it just isn't remembered after a reload.
  }
}

/**
 * The theme being shown and a way to switch it. Until the owner picks one, the board follows the
 * computer's setting, also when that changes while the board is open.
 */
export function useColorTheme(): {
  theme: ColorTheme
  switchTheme: () => void
} {
  const [theme, setTheme] = useState<ColorTheme>(themeOnPage)

  useEffect(() => {
    const computerSetting = window.matchMedia(COMPUTER_PREFERS_DARK_QUERY)
    const followComputer = () => {
      if (hasSavedTheme()) return
      const next = computerSetting.matches ? "dark" : "light"
      showTheme(next)
      setTheme(next)
    }
    computerSetting.addEventListener("change", followComputer)
    return () => computerSetting.removeEventListener("change", followComputer)
  }, [])

  const switchTheme = () => {
    const next = theme === "dark" ? "light" : "dark"
    showTheme(next)
    saveTheme(next)
    setTheme(next)
  }

  return { theme, switchTheme }
}
