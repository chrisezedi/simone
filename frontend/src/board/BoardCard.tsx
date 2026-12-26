import { memo } from "react"

import type { BriefSummaryOut } from "@/api/generated"
import { cn } from "@/lib/utils"
import { DeliveryLines } from "@/publishing/DeliveryLine"

import {
  badgeText,
  cardLabel,
  displayFor,
  hasPassedBrief,
  isActiveState,
  isReadyToPost,
  noteHeading,
  offersMoveToIssues,
  offersRetryResearch,
  questionOnCard,
  scriptActionFor,
  showsSteps,
  stopActionFor,
  videoActionFor,
} from "./cardDisplay"
import { CardCover } from "./CardCover"
import { MoveToIssuesButton } from "./MoveToIssuesButton"
import { RetryResearchButton } from "./RetryResearchButton"
import { ScriptButton } from "./ScriptButton"
import { StateBadge } from "./StateBadge"
import { StateIcon } from "./StateIcon"
import { StepProgress } from "./StepProgress"
import { StopVideoButton } from "./StopVideoButton"
import { secondsAsTime, startedAgo } from "./time"
import { VideoButton } from "./VideoButton"

type BoardCardProps = {
  item: BriefSummaryOut
  /** Current time in ms, for "Started N min ago". */
  now: number
  /** Opens the summary panel (part 2). Without it the card is not interactive. */
  onOpen?: (id: string) => void
}

/** "Video $1.87": what the brief's video cost so far (every try); `null` when nothing yet. */
export function videoCostLine(costUsd: number | null): string | null {
  if (costUsd === null || costUsd <= 0) return null
  return `Video $${costUsd.toFixed(2)}`
}

function factLine(factCount: number | null): string | null {
  if (factCount === null) return null
  return factCount === 1 ? "1 fact" : `${factCount} facts`
}

/** The states whose script is written, so the line under the card says "Script ready". */
const SCRIPT_WRITTEN_STATES: ReadonlySet<string> = new Set([
  "script_ready",
  "waiting_for_video",
  "making_video",
  "stopping_video",
])

/**
 * How far a card in Issues had come: "Verified" until its script is written, then "Script ready",
 * "Video ready", and "Published" once its video is on at least one platform. Only Issues needs
 * it: elsewhere the column's name says it.
 */
function progressInIssues(state: string, isPosted: boolean): string {
  if (isPosted) return "Published"
  if (state === "video_ready") return "Video ready"
  return SCRIPT_WRITTEN_STATES.has(state) ? "Script ready" : "Verified"
}

/** The states whose card shows no badge: the work went well. */
const QUIET_STATES: ReadonlySet<string> = new Set([
  "ready",
  "script_ready",
  "video_ready",
])

/**
 * One topic: called a card everywhere, drawn as a row of its column with a line between rows.
 * Renders from `card` alone; the state's look comes from `displayFor`.
 */
export const BoardCard = memo(function BoardCard({
  item,
  now,
  onOpen,
}: BoardCardProps) {
  const { card } = item
  const display = displayFor(card.state)
  const label = cardLabel(item.topic, card)
  const inProgress = isActiveState(card.state)
  // A card that ended badly (or in a state this board doesn't know) shows its badge and reason.
  const showsBadge = !inProgress && !QUIET_STATES.has(card.state)
  // In the other columns the column's own name says it.
  const showsProgressInIssues =
    card.in_issues === true && !showsBadge && hasPassedBrief(card.state)
  const scriptAction = scriptActionFor(card.state)
  const videoAction = videoActionFor(card.state)
  const stopAction = stopActionFor(card.state)
  const heading = noteHeading(card)
  const deliveries = card.deliveries ?? []
  const isPosted = deliveries.some((delivery) => delivery.status === "posted")
  const question = questionOnCard(item.topic, card)

  const body = (
    <>
      <div className="flex items-start justify-between gap-3">
        <h3 className="text-[0.9375rem] leading-5 font-semibold tracking-[-0.005em] text-balance break-words text-ink first-letter:uppercase">
          {item.topic}
        </h3>
        {inProgress && (
          <StateIcon
            name={display.icon}
            className="mt-0.5 size-3.5 text-progress"
          />
        )}
      </div>
      {question !== null && (
        <p className="-mt-1 text-sm break-words text-ink-soft">
          {question.label !== null && (
            <>
              <span className="font-medium">{`${question.label}:`}</span>{" "}
            </>
          )}
          <span>{question.question}</span>
        </p>
      )}
      {showsSteps(card.state) ? (
        <StepProgress step={card.step} progressSentence={badgeText(card)} />
      ) : (
        inProgress && (
          <span className="text-xs font-medium text-ink">
            {badgeText(card)}
          </span>
        )
      )}
      {showsBadge && <StateBadge card={card} />}
      {showsProgressInIssues && (
        <p className="inline-flex items-center gap-1 text-xs font-medium text-ink-soft">
          <StateIcon name="check" className="size-3.5" />
          {progressInIssues(card.state, isPosted)}
        </p>
      )}
      {card.reason !== null && (
        <p className="text-sm break-words text-ink-soft">{card.reason}</p>
      )}
      {card.is_writing_post === true && (
        // A finished video whose post is being written; its state stays "Video ready".
        <p className="flex items-center gap-1.5 text-xs font-medium text-ink">
          <StateIcon name="spinner" className="size-3.5 text-progress" />
          Writing post…
        </p>
      )}
      {heading !== null && (
        // The start of the owner's note; the panel shows it all, to read and edit.
        <div className="rounded-md bg-quiet-grey px-2.5 py-2 text-xs">
          <p className="font-semibold text-ink">{heading}</p>
          <p className="line-clamp-2 break-words text-ink-muted">{card.note}</p>
        </div>
      )}
    </>
  )

  return (
    <article
      aria-label={label}
      data-tone={display.tone}
      data-state={card.state}
      className={cn(
        // shrink-0: in a full column the list scrolls; the cards never squash.
        "relative flex shrink-0 flex-col",
        onOpen !== undefined &&
          "hover:bg-quiet-grey/70 has-[[data-open-card]:focus-visible]:inset-ring-2 has-[[data-open-card]:focus-visible]:inset-ring-ring motion-safe:transition-colors motion-safe:duration-150"
      )}
    >
      {card.state === "video_ready" && <CardCover briefId={item.id} />}
      <div className="flex flex-col gap-2 px-3.5 py-3">
        {isReadyToPost(card) && (
          <p className="-mb-1 text-xs font-semibold text-brand-ink">
            Ready to post
          </p>
        )}
        {onOpen === undefined ? (
          <div className="flex flex-col gap-2">{body}</div>
        ) : (
          // Its ::after covers the whole card, so a click anywhere opens the panel; the card's own
          // buttons and links sit above it (z-10), beside this button and never inside it.
          <button
            type="button"
            data-open-card
            aria-label={label}
            aria-haspopup="dialog"
            onClick={() => onOpen(item.id)}
            className="flex w-full flex-col gap-2 text-left outline-none after:absolute after:inset-0"
          >
            {body}
          </button>
        )}
        <DeliveryLines
          deliveries={deliveries}
          className="relative z-10 flex-row flex-wrap gap-x-3.5 self-start"
        />
        <div className="relative z-10 flex flex-col items-start gap-2 self-start empty:hidden">
          {offersRetryResearch(card.state) && (
            <RetryResearchButton briefId={item.id} />
          )}
          {scriptAction !== null && (
            <ScriptButton briefId={item.id} action={scriptAction} />
          )}
          {videoAction !== null && (
            <VideoButton briefId={item.id} action={videoAction} />
          )}
          {stopAction !== null && (
            <StopVideoButton briefId={item.id} action={stopAction} />
          )}
        </div>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-ink-soft tabular-nums empty:hidden">
          {lastLineTexts(item, now).map((text) => (
            <span key={text} className="whitespace-nowrap">
              {text}
            </span>
          ))}
          {offersMoveToIssues(card) && (
            <MoveToIssuesButton briefId={item.id} asIcon />
          )}
        </div>
      </div>
    </article>
  )
})

/** The card's last line: "Started 3 min ago", "13 facts", "Video $2.01", "34 min" (all stages). */
function lastLineTexts(item: BriefSummaryOut, now: number): string[] {
  const { card } = item
  return [
    card.state === "running" ? startedAgo(item.created_at, now) : null,
    factLine(card.fact_count),
    videoCostLine(card.video_cost_usd ?? null),
    card.times == null ? null : secondsAsTime(card.times.total_seconds),
  ].filter((text) => text !== null)
}
