import { useSyncExternalStore } from "react"

/** From this width, Issues fits two cards side by side next to the other stages. */
const WIDE_WINDOW = "(min-width: 72rem)"

function onWindowWidthChange(changed: () => void) {
  const wideWindow = window.matchMedia(WIDE_WINDOW)
  wideWindow.addEventListener("change", changed)
  return () => wideWindow.removeEventListener("change", changed)
}

/** Whether the window is wide enough for Issues to show two cards side by side. */
export function useHasRoomForWideIssues(): boolean {
  return useSyncExternalStore(
    onWindowWidthChange,
    () => window.matchMedia(WIDE_WINDOW).matches
  )
}
