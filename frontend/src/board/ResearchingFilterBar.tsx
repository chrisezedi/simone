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
      variant="outline"
      size="sm"
      spacing={0}
      value={[value]}
      onValueChange={(values) => {
        // Pressing the selected item again would leave nothing chosen; keep the current filter.
        const next = values[0]
        if (next !== undefined && isResearchingFilter(next)) onChange(next)
      }}
      className="flex-wrap"
    >
      {RESEARCHING_FILTERS.map((filter) => (
        <ToggleGroupItem
          key={filter.value}
          value={filter.value}
          className="aria-pressed:bg-primary aria-pressed:text-primary-foreground aria-pressed:hover:bg-primary/90"
        >
          {filter.label}
        </ToggleGroupItem>
      ))}
    </ToggleGroup>
  )
}
