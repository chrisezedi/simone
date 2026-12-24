import { memo } from "react"

import type { BriefSummaryOut, CardTimes } from "@/api/generated"
import { cn } from "@/lib/utils"
import { YouTubeLink } from "@/publishing/YouTubeLink"

import {
  angleShown,
  badgeText,
  cardLabel,
  displayFor,
  hasPassedBrief,
  isActiveState,
  noteHint,
  offersMoveToIssues,
  offersRetryResearch,
  scriptActionFor,
  showsSteps,
  stopActionFor,
  videoActionFor,
} from "./cardDisplay"
import { MoveToIssuesButton } from "./MoveToIssuesButton"
import { RetryResearchButton } from "./RetryResearchButton"
import { ScriptButton } from "./ScriptButton"
import { StateBadge, TONE_CLASSES } from "./StateBadge"
import { StateIcon } from "./StateIcon"
import { StepTrack } from "./StepTrack"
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

/** "Research 6 min", "Script 50 s", "Video 28 min": each finished stage's time. */
function stageTimes(times: CardTimes): string[] {
  const stages: [string, number | null][] = [
    ["Research", times.research_seconds],
    ["Script", times.script_seconds],
    ["Video", times.video_seconds],
  ]
  return stages.flatMap(([name, seconds]) =>
    seconds === null ? [] : [`${name} ${secondsAsTime(seconds)}`]
  )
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
 * The line under a passed brief: "Verified" while it waits for or is getting its script, "Script
 * ready" once the script is written, "Video ready" once its video is made, and "Published" once
 * that video is on YouTube (also when the card was then moved to Issues).
 */
function passedLine(state: string, youtubeAddress: string | null): string {
  if (youtubeAddress !== null) return "Published"
  if (state === "video_ready") return "Video ready"
  return SCRIPT_WRITTEN_STATES.has(state) ? "Script ready" : "Verified"
}

/** The states whose card shows nothing but the line under it: the work went well. */
const QUIET_STATES: ReadonlySet<string> = new Set([
  "ready",
  "script_ready",
  "video_ready",
])

/** One topic. Renders from `card` alone; the state's look comes from `displayFor`. */
export const BoardCard = memo(function BoardCard({
  item,
  now,
  onOpen,
}: BoardCardProps) {
  const { card } = item
  const display = displayFor(card.state)
  const label = cardLabel(item.topic, card)
  const tone = TONE_CLASSES[display.tone]
  const running = card.state === "running"
  const withSteps = showsSteps(card.state)
  const inProgress = isActiveState(card.state)
  const passed = hasPassedBrief(card.state)
  // Cards whose work is in progress or whose brief passed are the ones to look at; the rest
  // recede.
  const emphasised = running || passed
  // A card that ended badly (or in a state this board doesn't know) shows its badge and reason.
  const showsBadge = !inProgress && !QUIET_STATES.has(card.state)
  const showsRetryResearch = offersRetryResearch(card.state)
  const scriptAction = scriptActionFor(card.state)
  const videoAction = videoActionFor(card.state)
  const stopAction = stopActionFor(card.state)
  const showsMoveToIssues = offersMoveToIssues(card)
  const note = noteHint(card)
  const facts = factLine(card.fact_count)
  const videoCost = videoCostLine(card.video_cost_usd ?? null)
  const angle = angleShown(
    card.angle_question,
    card.angle_source,
    card.angle_attempt
  )

  const body = (
    <>
      <div className="flex items-start justify-between gap-3">
        <h3
          className={cn(
            "font-serif text-lg font-medium tracking-[-0.005em] break-words",
            emphasised ? "text-ink" : "text-ink-muted"
          )}
        >
          {item.topic}
        </h3>
        {inProgress && (
          <StateIcon
            name={display.icon}
            className={cn("mt-1 size-3.5", tone.icon)}
          />
        )}
      </div>
      {angle !== null && (
        // The question the brief answers, under the topic, with who asked it.
        <p className="-mt-1 text-sm break-words text-ink-soft">
          <span className="font-medium">{`${angle.label}:`}</span>{" "}
          <span className="text-ink">{angle.question}</span>
        </p>
      )}
      {withSteps ? (
        // Track beside the label on a wide card, above it on a narrow one (same on every card).
        <div className="flex flex-col items-start gap-1.5 @md:flex-row @md:items-center @md:gap-2.5">
          <StepTrack step={card.step} />
          <span className="text-xs font-medium text-ink">
            {badgeText(card)}
          </span>
        </div>
      ) : inProgress ? (
        // Writing the script, or a video waiting its turn: the words alone.
        <span className="text-xs font-medium text-ink">{badgeText(card)}</span>
      ) : showsBadge ? (
        // A card that ended badly: its badge with the fact count beside it, then the reason.
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <StateBadge card={card} />
          {facts !== null && (
            <span className="text-xs text-ink-soft">{facts}</span>
          )}
          {videoCost !== null && (
            <span className="text-xs text-ink-soft">{videoCost}</span>
          )}
        </div>
      ) : null}
      {card.reason !== null && (
        <p className="text-sm text-ink-soft">{card.reason}</p>
      )}
      {card.is_writing_post === true && (
        // A finished video whose post is being written; its state stays "Video ready".
        <p className="flex items-center gap-1.5 text-xs font-medium text-ink">
          <StateIcon name="spinner" className="size-3.5 text-running" />
          Writing post…
        </p>
      )}
      {card.is_posting === true && (
        <p className="flex items-center gap-1.5 text-xs font-medium text-ink">
          <StateIcon name="spinner" className="size-3.5 text-running" />
          Posting to YouTube…
        </p>
      )}
      {card.posting_failure_reason != null && (
        <p className="text-sm text-failed-ink">
          {`Not posted. ${card.posting_failure_reason}`}
        </p>
      )}
      {(running || (passed && !showsBadge)) && (
        <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-ink-soft">
          {passed && (
            <span className="inline-flex items-center gap-1 font-medium text-ready-ink">
              <StateIcon name="check" className="size-3.5" />
              {passedLine(card.state, card.youtube_address ?? null)}
            </span>
          )}
          {running && <span>{startedAgo(item.created_at, now)}</span>}
          {facts !== null && <span>{facts}</span>}
          {videoCost !== null && <span>{videoCost}</span>}
        </p>
      )}
      {card.times != null && (
        <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-ink-soft">
          {stageTimes(card.times).map((stageTime) => (
            <span key={stageTime} className="whitespace-nowrap">
              {stageTime}
            </span>
          ))}
          <span className="font-medium whitespace-nowrap text-ink">
            {`Total ${secondsAsTime(card.times.total_seconds)}`}
          </span>
        </p>
      )}
      {note !== null && (
        // The owner left a note on this card (it is read and edited in the card's panel).
        <p className="text-xs font-medium text-ink-soft">{note}</p>
      )}
    </>
  )

  return (
    <article
      aria-label={label}
      data-tone={display.tone}
      data-state={card.state}
      className={cn(
        "@container rounded-lg border border-hairline text-card-foreground motion-safe:transition-[border-color,box-shadow] motion-safe:duration-150",
        emphasised
          ? cn(
              "border-l-2 bg-surface shadow-[0_1px_2px_rgb(27_36_48/0.05)]",
              tone.card
            )
          : "bg-surface/70",
        // A quiet border change for clickable cards; the left accent keeps its colour.
        onOpen !== undefined &&
          "hover:border-y-hairline-strong hover:border-r-hairline-strong",
        onOpen !== undefined && !emphasised && "hover:border-l-hairline-strong"
      )}
    >
      {onOpen === undefined ? (
        <div className="flex flex-col gap-2.5 px-4 py-3.5">{body}</div>
      ) : (
        <button
          type="button"
          aria-label={label}
          aria-haspopup="dialog"
          onClick={() => onOpen(item.id)}
          className="flex w-full flex-col gap-2.5 rounded-lg px-4 py-3.5 text-left outline-none focus-visible:ring-[3px] focus-visible:ring-ring/40"
        >
          {body}
        </button>
      )}
      {/* Beside the open button, never inside it: a button can't hold another. */}
      {card.youtube_address != null && (
        <div className="-mt-1 px-4 pb-3.5">
          <YouTubeLink address={card.youtube_address} />
        </div>
      )}
      {showsRetryResearch && (
        <div className="-mt-1 px-4 pb-3.5">
          <RetryResearchButton briefId={item.id} />
        </div>
      )}
      {scriptAction !== null && (
        <div className="-mt-1 px-4 pb-3.5">
          <ScriptButton briefId={item.id} action={scriptAction} />
        </div>
      )}
      {videoAction !== null && (
        <div className="-mt-1 px-4 pb-3.5">
          <VideoButton briefId={item.id} action={videoAction} />
        </div>
      )}
      {stopAction !== null && (
        <div className="-mt-1 px-4 pb-3.5">
          <StopVideoButton briefId={item.id} action={stopAction} />
        </div>
      )}
      {showsMoveToIssues && (
        <div className="-mt-2 px-4 pb-2.5">
          <MoveToIssuesButton briefId={item.id} />
        </div>
      )}
    </article>
  )
})
