import { WifiOff } from "lucide-react"
import { useMemo, useState, type ReactNode } from "react"

import type { BriefSummaryOut } from "@/api/generated"
import { Button } from "@/components/ui/button"
import { Skeleton } from "@/components/ui/skeleton"

import { BoardCard } from "./BoardCard"
import { BoardColumn } from "./BoardColumn"
import { isConnectionLost, useBoardQuery } from "./boardQuery"
import {
  ISSUES_FILTERS,
  boardSummary,
  columnFor,
  isActiveState,
  passesIssuesFilter,
  type IssuesFilter,
} from "./cardDisplay"
import { IssuesFilterBar } from "./IssuesFilterBar"
import { clockTime, useNow } from "./time"

type BoardProps = {
  /** Shown at the top of the board, next to the title (part 2: the Add topic button). */
  headerActions?: ReactNode
  /** Shown in the empty Researching column under "No topics yet" (part 2: Add topic). */
  emptyResearchingAction?: ReactNode
  /** Called with a card's id when it is opened (part 2: the summary panel). */
  onOpenCard?: (id: string) => void
}

type Columns = {
  researching: BriefSummaryOut[]
  briefReady: BriefSummaryOut[]
  scriptReady: BriefSummaryOut[]
  videoReady: BriefSummaryOut[]
  published: BriefSummaryOut[]
  issues: BriefSummaryOut[]
}

/** Splits the list by `card.column` (checked at run time), keeping the API's newest-first order. */
function splitColumns(items: BriefSummaryOut[]): Columns {
  const columns: Columns = {
    researching: [],
    briefReady: [],
    scriptReady: [],
    videoReady: [],
    published: [],
    issues: [],
  }
  for (const item of items) {
    const column = columnFor(item.card.column, item.card.state)
    if (column === "issues") {
      columns.issues.push(item)
    } else if (column === "published") {
      columns.published.push(item)
    } else if (column === "video_ready") {
      columns.videoReady.push(item)
    } else if (column === "script_ready") {
      columns.scriptReady.push(item)
    } else if (column === "brief_ready") {
      columns.briefReady.push(item)
    } else {
      columns.researching.push(item)
    }
  }
  return columns
}

export function Board({
  headerActions,
  emptyResearchingAction,
  onOpenCard,
}: BoardProps) {
  const board = useBoardQuery()
  const [filter, setFilter] = useState<IssuesFilter>("all")
  const now = useNow()

  const items = board.data?.items
  const columns = useMemo(() => splitColumns(items ?? []), [items])
  const shownInIssues = columns.issues.filter((item) =>
    passesIssuesFilter(item.card.state, filter)
  )
  const videosBeingMade = columns.scriptReady.filter((item) =>
    isActiveState(item.card.state)
  ).length

  return (
    // Side by side (md and up), the board fits the window and each column scrolls on its own, so
    // a long column never makes the whole page scroll. Stacked on a phone, the page scrolls. Wide
    // enough for six columns on a large screen.
    <div className="mx-auto flex w-full max-w-[100rem] flex-col gap-5 px-4 py-5 sm:gap-6 sm:px-8 sm:py-8 md:h-dvh">
      <header className="flex shrink-0 flex-wrap items-end justify-between gap-x-4 gap-y-3 border-b border-hairline pb-5">
        <div className="flex flex-col gap-1">
          <h1
            tabIndex={-1}
            className="font-serif text-[1.75rem] leading-none font-medium tracking-[-0.015em] text-ink outline-none"
          >
            Simone
          </h1>
          {/* Plain text, not a live region: it changes on every poll. */}
          {board.data !== undefined && (
            <p className="text-sm text-ink-soft">
              {boardSummary({
                researching: columns.researching.length,
                briefsReady: columns.briefReady.length,
                scriptsReady: columns.scriptReady.length,
                videosBeingMade,
                videosReady: columns.videoReady.length,
                published: columns.published.length,
                inIssues: columns.issues.length,
              })}
            </p>
          )}
        </div>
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
          {/* min-h-0 lets this row shrink to the space left under the header; flex items otherwise
              grow to fit all their cards and the page scrolls again. On a window too narrow for
              six columns at their smallest, the row scrolls sideways (p-1 and -m-1 keep the
              columns' edges from being clipped). */}
          <div className="flex flex-col gap-4 md:-m-1 md:min-h-0 md:flex-1 md:flex-row md:items-start md:gap-4 md:overflow-x-auto md:p-1">
            <BoardColumn
              id="researching"
              title="Researching"
              count={columns.researching.length}
              isEmpty={columns.researching.length === 0}
              empty={
                <>
                  <p>No topics yet</p>
                  {emptyResearchingAction}
                </>
              }
            >
              {columns.researching.map((item) => (
                <BoardCard
                  key={item.id}
                  item={item}
                  now={now}
                  onOpen={onOpenCard}
                />
              ))}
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
            <BoardColumn
              id="script-ready"
              title="Script ready"
              count={columns.scriptReady.length}
              isEmpty={columns.scriptReady.length === 0}
              empty={<p>Briefs whose script is written appear here</p>}
            >
              {columns.scriptReady.map((item) => (
                <BoardCard
                  key={item.id}
                  item={item}
                  now={now}
                  onOpen={onOpenCard}
                />
              ))}
            </BoardColumn>
            <BoardColumn
              id="video-ready"
              title="Video ready"
              count={columns.videoReady.length}
              isEmpty={columns.videoReady.length === 0}
              empty={<p>Finished videos appear here</p>}
            >
              {columns.videoReady.map((item) => (
                <BoardCard
                  key={item.id}
                  item={item}
                  now={now}
                  onOpen={onOpenCard}
                />
              ))}
            </BoardColumn>
            <BoardColumn
              id="published"
              title="Published"
              count={columns.published.length}
              isEmpty={columns.published.length === 0}
              empty={<p>Posted videos appear here</p>}
            >
              {columns.published.map((item) => (
                <BoardCard
                  key={item.id}
                  item={item}
                  now={now}
                  onOpen={onOpenCard}
                />
              ))}
            </BoardColumn>
            <BoardColumn
              id="issues"
              title="Issues"
              count={columns.issues.length}
              isEmpty={columns.issues.length === 0}
              toolbar={<IssuesFilterBar value={filter} onChange={setFilter} />}
              empty={
                <p>
                  Failed research and cards you move here wait to be looked at
                </p>
              }
            >
              {shownInIssues.length === 0 ? (
                <FilterMatchesNothing
                  filter={filter}
                  onShowAll={() => setFilter("all")}
                />
              ) : (
                shownInIssues.map((item) => (
                  <BoardCard
                    key={item.id}
                    item={item}
                    now={now}
                    onOpen={onOpenCard}
                  />
                ))
              )}
            </BoardColumn>
          </div>
          {board.data.next_cursor !== null && (
            <p className="shrink-0 text-center text-xs text-ink-soft">
              Showing the latest 100 topics
            </p>
          )}
        </>
      )}
    </div>
  )
}

/** Issues has cards, but none in the chosen state. */
function FilterMatchesNothing({
  filter,
  onShowAll,
}: {
  filter: IssuesFilter
  onShowAll: () => void
}) {
  const label =
    ISSUES_FILTERS.find((option) => option.value === filter)?.label ?? filter
  return (
    <div className="flex flex-col items-center gap-3 rounded-lg border border-dashed border-hairline-strong px-6 py-8 text-center text-sm text-ink-soft">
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
      className="flex items-center gap-2.5 rounded-lg border border-running/25 bg-running-tint px-3.5 py-2.5 text-sm text-running-ink"
    >
      <WifiOff aria-hidden="true" className="size-4 shrink-0 text-running" />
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
      className="flex flex-col items-center gap-1.5 rounded-2xl border border-hairline bg-surface px-6 py-12 text-center"
    >
      <p className="font-medium text-ink">Couldn't reach Simone</p>
      <p className="text-sm text-ink-soft">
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
      className="flex flex-col gap-4 md:flex-row md:gap-5"
    >
      {[0, 1, 2, 3, 4, 5].map((column) => (
        <div
          key={column}
          className="flex flex-1 flex-col gap-3 rounded-2xl border border-hairline p-4"
        >
          <Skeleton className="h-5 w-32 bg-hairline motion-reduce:animate-none" />
          <Skeleton className="h-24 w-full rounded-lg bg-surface motion-reduce:animate-none" />
          <Skeleton className="h-24 w-full rounded-lg bg-surface motion-reduce:animate-none" />
        </div>
      ))}
    </div>
  )
}
