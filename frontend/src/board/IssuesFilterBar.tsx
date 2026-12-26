import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"

import {
  ISSUES_FILTERS,
  isIssuesFilter,
  type IssuesFilter,
} from "./cardDisplay"

type Props = {
  value: IssuesFilter
  onChange: (value: IssuesFilter) => void
}

/** All / Failed checks / Couldn't finish. Local UI state; never changes the fetch. */
export function IssuesFilterBar({ value, onChange }: Props) {
  return (
    <ToggleGroup
      aria-label="Filter Issues"
      size="sm"
      spacing={0.5}
      value={[value]}
      onValueChange={(values) => {
        // Pressing the selected item again would leave nothing chosen; keep the current filter.
        const next = values[0]
        if (next !== undefined && isIssuesFilter(next)) onChange(next)
      }}
      className="-ml-1 flex-wrap"
    >
      {ISSUES_FILTERS.map((filter) => (
        <ToggleGroupItem
          key={filter.value}
          value={filter.value}
          className="h-7 rounded-md px-2 text-xs text-ink-soft hover:bg-quiet-grey hover:text-ink aria-pressed:bg-quiet-grey-strong aria-pressed:font-semibold aria-pressed:text-ink"
        >
          {filter.label}
        </ToggleGroupItem>
      ))}
    </ToggleGroup>
  )
}
