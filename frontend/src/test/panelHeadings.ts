import { within } from "@testing-library/react"

/**
 * The panel's section headings in order, leaving out "Your note" (the owner's note box, which
 * every card's panel has above its brief sections).
 */
export function panelHeadingsWithoutNoteBox(
  panel: HTMLElement
): (string | null)[] {
  return within(panel)
    .queryAllByRole("heading", { level: 3 })
    .map((heading) => heading.textContent)
    .filter((title) => title !== "Your note")
}
