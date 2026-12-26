import { Moon, Sun } from "lucide-react"

import { useColorTheme } from "./colorTheme"

/** Switches between the light and the dark board; the picture is the one it switches to. */
export function ColorThemeButton() {
  const { theme, switchTheme } = useColorTheme()
  const label = theme === "dark" ? "Use light mode" : "Use dark mode"
  const Icon = theme === "dark" ? Sun : Moon
  return (
    <button
      type="button"
      aria-label={label}
      title={label}
      onClick={switchTheme}
      className="grid size-9 cursor-pointer place-items-center rounded-md text-ink-soft outline-none hover:bg-quiet-grey-strong hover:text-ink focus-visible:ring-2 focus-visible:ring-ring"
    >
      <Icon aria-hidden="true" className="size-4.5" />
    </button>
  )
}
