import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"

import {
  RESEARCHING_FILTERS,
  isResearchingFilter,
  type ResearchingFilter,
} from "./cardDisplay"

type Props = {
  value: ResearchingFilter
  onChange: (value: ResearchingFilter) => void
}

/** All / Running / Failed checks / Couldn't finish. Local UI state; never changes the fetch. */
export function ResearchingFilterBar({ value, onChange }: Props) {
  return (
    <ToggleGroup
      aria-label="Filter Researching"
      size="sm"
      spacing={0.5}
      value={[value]}
      onValueChange={(values) => {
        // Pressing the selected item again would leave nothing chosen; keep the current filter.
        const next = values[0]
        if (next !== undefined && isResearchingFilter(next)) onChange(next)
      }}
      className="flex-wrap rounded-lg border border-hairline bg-surface p-0.5"
    >
      {RESEARCHING_FILTERS.map((filter) => (
        <ToggleGroupItem
          key={filter.value}
          value={filter.value}
          className="h-7 rounded-md px-2 text-xs text-ink-soft hover:bg-paper hover:text-ink aria-pressed:bg-ink aria-pressed:text-white aria-pressed:hover:bg-ink aria-pressed:hover:text-white sm:px-2.5"
        >
          {filter.label}
        </ToggleGroupItem>
      ))}
    </ToggleGroup>
  )
}
