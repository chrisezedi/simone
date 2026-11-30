import { WifiOff } from "lucide-react"
import { useMemo, useState, type ReactNode } from "react"

import type { BriefSummaryOut } from "@/api/generated"
import { Button } from "@/components/ui/button"
import { Skeleton } from "@/components/ui/skeleton"

import { BoardCard } from "./BoardCard"
import { BoardColumn } from "./BoardColumn"
import { isConnectionLost, useBoardQuery } from "./boardQuery"
import {
  RESEARCHING_FILTERS,
  columnFor,
  isCardState,
  passesFilter,
  type ResearchingFilter,
} from "./cardDisplay"
import { ResearchingFilterBar } from "./ResearchingFilterBar"
import { clockTime, useNow } from "./time"

type BoardProps = {
  /** Shown at the top of the board, next to the title (part 2: the Add topic button). */
  headerActions?: ReactNode
  /** Shown in the empty Researching column under "No topics yet" (part 2: Add topic). */
  emptyResearchingAction?: ReactNode
  /** Called with a card's id when it is opened (part 2: the summary panel). */
  onOpenCard?: (id: string) => void
}

type Columns = { researching: BriefSummaryOut[]; briefReady: BriefSummaryOut[] }

/** Splits the list by `card.column` (checked at run time), keeping the API's newest-first order. */
function splitColumns(items: BriefSummaryOut[]): Columns {
  const columns: Columns = { researching: [], briefReady: [] }
  for (const item of items) {
    if (columnFor(item.card.column, item.card.state) === "brief_ready") {
      columns.briefReady.push(item)
    } else {
      columns.researching.push(item)
    }
  }
  return columns
}

function visibleInResearching(
  item: BriefSummaryOut,
  filter: ResearchingFilter
): boolean {
  // An unknown state only shows under All.
  if (!isCardState(item.card.state)) return filter === "all"
  return passesFilter(item.card.state, filter)
}

export function Board({
  headerActions,
  emptyResearchingAction,
  onOpenCard,
}: BoardProps) {
  const board = useBoardQuery()
  const [filter, setFilter] = useState<ResearchingFilter>("all")
  const now = useNow()

  const items = board.data?.items
  const columns = useMemo(() => splitColumns(items ?? []), [items])
  const shownInResearching = columns.researching.filter((item) =>
    visibleInResearching(item, filter)
  )

  return (
    <div className="mx-auto flex w-full max-w-6xl flex-col gap-4 p-4 sm:p-6">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="font-heading text-xl font-semibold">Simone</h1>
        {headerActions}
      </header>
      {board.data === undefined ? (
        board.isError ? (
          <FirstLoadOffline />
        ) : (
          <BoardSkeleton />
        )
      ) : (
        <>
          {isConnectionLost(board) && (
            <ConnectionLostBar updatedAt={board.dataUpdatedAt} />
          )}
          <div className="flex flex-col gap-4 md:flex-row md:items-start">
            <BoardColumn
              id="researching"
              title="Researching"
              count={columns.researching.length}
              isEmpty={columns.researching.length === 0}
              toolbar={
                <ResearchingFilterBar value={filter} onChange={setFilter} />
              }
              empty={
                <>
                  <p>No topics yet</p>
                  {emptyResearchingAction}
                </>
              }
            >
              {shownInResearching.length === 0 ? (
                <FilterMatchesNothing
                  filter={filter}
                  onShowAll={() => setFilter("all")}
                />
              ) : (
                shownInResearching.map((item) => (
                  <BoardCard
                    key={item.id}
                    item={item}
                    now={now}
                    onOpen={onOpenCard}
                  />
                ))
              )}
            </BoardColumn>
            <BoardColumn
              id="brief-ready"
              title="Brief ready"
              count={columns.briefReady.length}
              isEmpty={columns.briefReady.length === 0}
              empty={<p>Briefs that pass their checks appear here</p>}
            >
              {columns.briefReady.map((item) => (
                <BoardCard
                  key={item.id}
                  item={item}
                  now={now}
                  onOpen={onOpenCard}
                />
              ))}
            </BoardColumn>
          </div>
          {board.data.next_cursor !== null && (
            <p className="text-center text-sm text-muted-foreground">
              Showing the latest 100 topics
            </p>
          )}
        </>
      )}
    </div>
  )
}

/** Researching has cards, but none in the chosen state. */
function FilterMatchesNothing({
  filter,
  onShowAll,
}: {
  filter: ResearchingFilter
  onShowAll: () => void
}) {
  const label =
    RESEARCHING_FILTERS.find((option) => option.value === filter)?.label ??
    filter
  return (
    <div className="flex flex-col items-center gap-2 rounded-lg border border-dashed p-6 text-center text-sm text-muted-foreground">
      <p>No topics match “{label}”</p>
      <Button type="button" variant="outline" size="sm" onClick={onShowAll}>
        Show all
      </Button>
    </div>
  )
}

/** The API stopped answering after the board loaded: the cards stay, frozen at their last update. */
function ConnectionLostBar({ updatedAt }: { updatedAt: number }) {
  return (
    <div
      role="status"
      className="flex items-center gap-2 rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-950 dark:border-amber-800 dark:bg-amber-950 dark:text-amber-100"
    >
      <WifiOff aria-hidden="true" className="size-4 shrink-0" />
      <p>
        Connection lost, showing results from {clockTime(updatedAt)}. Retrying…
      </p>
    </div>
  )
}

function FirstLoadOffline() {
  return (
    <div
      role="alert"
      className="flex flex-col items-center gap-1 rounded-xl border p-10 text-center"
    >
      <p className="font-medium">Couldn't reach Simone</p>
      <p className="text-sm text-muted-foreground">
        Is the API running? The board keeps retrying on its own.
      </p>
    </div>
  )
}

function BoardSkeleton() {
  return (
    <div
      aria-busy="true"
      aria-label="Loading the board"
      className="flex flex-col gap-4 md:flex-row"
    >
      {[0, 1].map((column) => (
        <div
          key={column}
          className="flex flex-1 flex-col gap-2 rounded-xl bg-muted/50 p-3"
        >
          <Skeleton className="h-5 w-32" />
          <Skeleton className="h-20 w-full" />
          <Skeleton className="h-20 w-full" />
        </div>
      ))}
    </div>
  )
}
