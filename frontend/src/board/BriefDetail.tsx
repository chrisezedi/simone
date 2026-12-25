import { useQuery, useQueryClient } from "@tanstack/react-query"
import { useEffect, useState, type ReactNode } from "react"

import type {
  BriefDocOut,
  CardOut,
  ClaimOut,
  FactCheckCountsOut,
  RemovedFactOut,
  ScriptOut,
  Source,
  UnsureFactOut,
} from "@/api/generated"
import { Button } from "@/components/ui/button"
import { Skeleton } from "@/components/ui/skeleton"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"

import { briefQueryKey, briefQueryOptions } from "./briefQuery"
import { angleShown, firstAngleLine, isActiveState } from "./cardDisplay"
import { Section } from "./PanelSection"
import { costLine, VideoSection } from "./VideoSection"

/**
 * Whether a URL from the API may become a link: only http(s). Anything else (`javascript:`,
 * `data:`, a bare word) is shown as text.
 */
export function isWebUrl(url: string): boolean {
  try {
    const { protocol } = new URL(url)
    return protocol === "http:" || protocol === "https:"
  } catch {
    return false
  }
}

/**
 * Asks for the brief again whenever the brief on hand was read when its card was in another
 * state or showed another video cost: the card changed while the panel was open (e.g. "Writing
 * script…" → "Script ready", or a post draft added to the cost), or the panel was closed and is
 * reopened after it changed. So the panel never shows a script or a cost the card has outgrown.
 */
function useRefetchWhenCardChanges(
  id: string,
  card: CardOut,
  cardWhenBriefWasRead: CardOut | undefined
) {
  const queryClient = useQueryClient()
  // The video's cost grows when a post draft is written; the panel's cost line must agree with
  // the card's.
  const stateChanged =
    cardWhenBriefWasRead !== undefined &&
    cardWhenBriefWasRead.state !== card.state
  const costChanged =
    cardWhenBriefWasRead !== undefined &&
    (cardWhenBriefWasRead.video_cost_usd ?? null) !==
      (card.video_cost_usd ?? null)
  useEffect(() => {
    if (!stateChanged && !costChanged) return
    void queryClient.invalidateQueries({ queryKey: briefQueryKey(id) })
  }, [
    queryClient,
    id,
    stateChanged,
    costChanged,
    card.state,
    card.video_cost_usd,
  ])
}

/**
 * A passed brief, read from `GET /briefs/{id}`, and its script once there is one. Every string
 * from the API is rendered as text by React; none of it is markup.
 */
export function BriefDetail({
  id,
  card,
  belowScript,
}: {
  id: string
  /** The card on the board: the brief is refetched while active and when its state or cost changes. */
  card: CardOut
  /** Shown under the script and above the brief (the owner's note box; owner, 2026-12-24). */
  belowScript: ReactNode
}) {
  const brief = useQuery(briefQueryOptions(id, isActiveState(card.state)))
  useRefetchWhenCardChanges(id, card, brief.data?.card)

  if (brief.data !== undefined) {
    const script = brief.data.script
    const video = brief.data.video
    return (
      <>
        {video !== null && video.status === "ready" && (
          <VideoSection
            briefId={id}
            topic={brief.data.topic}
            video={video}
            deliveries={card.deliveries ?? []}
          />
        )}
        {video !== null && video.status !== "ready" && video.cost_usd > 0 && (
          // A failed or unfinished video: what it cost so far, before Retry spends more.
          <div className="border-t border-hairline px-4 pt-5 pb-6">
            <Section title="Video">
              <p className="text-sm text-ink-soft">{costLine(video, true)}</p>
            </Section>
          </div>
        )}
        {/* The script, under the video when there is one, above the brief (owner, 2026-12-11). */}
        {script !== null && script.frames.length > 0 && (
          <ScriptSection
            script={script}
            question={brief.data.brief?.angle_question ?? null}
          />
        )}
        {belowScript}
        {brief.data.brief === null ? (
          <p className="px-4 pb-6 text-sm text-ink-soft">
            This brief has no content to show
          </p>
        ) : (
          <BriefBody
            doc={brief.data.brief}
            removedFacts={brief.data.removed_facts}
            angleAttempt={brief.data.angle_attempt}
            firstAngle={firstAngleLine(
              brief.data.first_angle_question,
              brief.data.first_angle_failure
            )}
          />
        )}
      </>
    )
  }
  if (brief.isError && !brief.isFetching) {
    return (
      <>
        {belowScript}
        <div
          role="alert"
          className="mx-4 mb-6 flex flex-col items-start gap-3 rounded-lg border border-hairline bg-surface px-4 py-3.5"
        >
          <p className="text-sm text-ink">Couldn't load the brief</p>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => void brief.refetch()}
          >
            Retry
          </Button>
        </div>
      </>
    )
  }
  return (
    <>
      {belowScript}
      <BriefSkeleton />
    </>
  )
}

/**
 * Why a brief failed its checks: the facts the judges were unsure about (they don't count towards
 * the minimum) and the facts they removed, each with the judges' reasons. Read from
 * `GET /briefs/{id}`, which keeps both even though the brief itself wasn't saved.
 */
export function FailedFactsDetail({ id }: { id: string }) {
  const brief = useQuery(briefQueryOptions(id, false))

  if (brief.data !== undefined) {
    const unsure = brief.data.unsure_facts
    const removed = brief.data.removed_facts
    const counts = brief.data.fact_check_counts
    if (counts === null && unsure.length === 0 && removed.length === 0)
      return null
    return (
      <div className="flex flex-col gap-7 border-t border-hairline px-4 pt-5 pb-8">
        {counts !== null && (
          <p className="text-sm text-ink">{factCheckCountsLine(counts)}</p>
        )}
        {unsure.length > 0 && (
          <Section title="Facts the checkers were unsure about">
            {(labelId) => (
              <ul aria-labelledby={labelId} className="flex flex-col gap-3">
                {unsure.map((fact) => (
                  <UnsureFact key={fact.id} unsure={fact} />
                ))}
              </ul>
            )}
          </Section>
        )}
        {removed.length > 0 && <RemovedFacts removedFacts={removed} />}
      </div>
    )
  }
  if (brief.isError && !brief.isFetching) {
    return (
      <p role="alert" className="px-4 pb-6 text-sm text-ink-soft">
        Couldn't load the facts that didn't pass
      </p>
    )
  }
  return <BriefSkeleton />
}

/** "8 facts checked: 7 passed, 1 unsure, 0 removed. 8 must pass." */
export function factCheckCountsLine(counts: FactCheckCountsOut): string {
  const facts = counts.checked === 1 ? "fact" : "facts"
  return (
    `${counts.checked} ${facts} checked: ${counts.passed} passed, ` +
    `${counts.unsure} unsure, ${counts.removed} removed. ${counts.needed} must pass.`
  )
}

function BriefSkeleton() {
  return (
    <div
      aria-busy="true"
      aria-label="Loading the brief"
      className="flex flex-col gap-3 px-4 pb-6"
    >
      <Skeleton className="h-4 w-24 bg-hairline motion-reduce:animate-none" />
      <Skeleton className="h-16 w-full bg-surface motion-reduce:animate-none" />
      <Skeleton className="h-4 w-20 bg-hairline motion-reduce:animate-none" />
      <Skeleton className="h-24 w-full bg-surface motion-reduce:animate-none" />
      <Skeleton className="h-24 w-full bg-surface motion-reduce:animate-none" />
    </div>
  )
}

function BriefBody({
  doc,
  removedFacts,
  angleAttempt,
  firstAngle,
}: {
  doc: BriefDocOut
  removedFacts: RemovedFactOut[]
  /** Which try the question is (2: Simone's second); from the brief's row, not its document. */
  angleAttempt: number | null
  /** "First angle: …" after Simone's second try; `null` otherwise. */
  firstAngle: string | null
}) {
  const sources = new Map(doc.sources.map((source) => [source.id, source]))
  // A brief made angle first leads with its question, then the answer; an old one has neither.
  const angle = angleShown(doc.angle_question, doc.angle_source, angleAttempt)

  return (
    <div className="flex flex-col gap-7 border-t border-hairline px-4 pt-5 pb-8">
      {angle !== null && (
        <Section title={angle.label}>
          <p className="font-serif text-[1.0625rem] leading-snug text-ink">
            {angle.question}
          </p>
          {firstAngle !== null && (
            <p className="text-sm text-ink-soft">{firstAngle}</p>
          )}
        </Section>
      )}
      {/* The answer sits in the panel's summary, under the angle (owner, 2026-12-24). */}
      {doc.summary !== null && (
        <Section title="Summary">
          <p className="text-[0.9375rem] leading-relaxed text-ink">
            {doc.summary.text}
          </p>
        </Section>
      )}
      {doc.angle !== null && (
        <Section title="Angle">
          <p className="text-[0.9375rem] leading-relaxed text-ink">
            {doc.angle.text}
          </p>
        </Section>
      )}
      {doc.key_points.length > 0 && (
        <Section title="Key points">
          {(labelId) => (
            <ul
              aria-labelledby={labelId}
              className="flex list-disc flex-col gap-1.5 pl-5 text-sm text-ink marker:text-ink-soft"
            >
              {doc.key_points.map((point) => (
                <li key={point.id}>{point.text}</li>
              ))}
            </ul>
          )}
        </Section>
      )}
      {/* What needs judging comes before the full list of facts (owner, 2026-12-10). */}
      {doc.caveats.length > 0 && (
        <Section title="Caveats">
          {(labelId) => (
            <ul
              aria-labelledby={labelId}
              className="flex list-disc flex-col gap-1.5 pl-5 text-sm text-ink marker:text-ink-soft"
            >
              {doc.caveats.map((caveat, index) => (
                <li key={index}>{caveat.text}</li>
              ))}
            </ul>
          )}
        </Section>
      )}
      {removedFacts.length > 0 && <RemovedFacts removedFacts={removedFacts} />}
      {doc.claims.length > 0 && (
        <Section title="Facts">
          {(labelId) => (
            <ol aria-labelledby={labelId} className="flex flex-col gap-3">
              {doc.claims.map((claim) => (
                <Fact key={claim.id} claim={claim} sources={sources} />
              ))}
            </ol>
          )}
        </Section>
      )}
    </div>
  )
}

/** How the script is shown: as prose to read, or frame by frame with what is seen. */
type ScriptView = "read" | "frames"

const SCRIPT_VIEWS: readonly { value: ScriptView; label: string }[] = [
  { value: "read", label: "Read" },
  { value: "frames", label: "Frames" },
]

function isScriptView(value: string): value is ScriptView {
  return value === "read" || value === "frames"
}

/** Sentences per paragraph in the Read view, so a long script doesn't come as one block. */
const SENTENCES_PER_PARAGRAPH = 3

/**
 * The script's words as paragraphs: the frames' lines joined as one text (a sentence often runs
 * over two frames), with a new paragraph every few sentences, only where a sentence ends.
 */
export function scriptParagraphs(lines: readonly string[]): string[] {
  const paragraphs: string[] = []
  let current: string[] = []
  let sentences = 0
  for (const line of lines) {
    const words = line.trim()
    if (words === "") continue
    current.push(words)
    if (/[.!?]["”’)]?$/.test(words)) sentences += 1
    if (sentences >= SENTENCES_PER_PARAGRAPH) {
      paragraphs.push(current.join(" "))
      current = []
      sentences = 0
    }
  }
  if (current.length > 0) paragraphs.push(current.join(" "))
  return paragraphs
}

/**
 * The written script. Read (the default): just what is said, as paragraphs. Frames: frame by
 * frame, what is said and what is seen, with the prompt version and the question it answers.
 */
function ScriptSection({
  script,
  question,
}: {
  script: ScriptOut
  /** The brief's angle question; `null` for an old brief. */
  question: string | null
}) {
  const [view, setView] = useState<ScriptView>("read")
  return (
    <div className="flex flex-col gap-2.5 border-t border-hairline px-4 pt-5 pb-8">
      <Section title="Script">
        {(labelId) => (
          <>
            <ToggleGroup
              aria-label="Show the script as"
              size="sm"
              spacing={0.5}
              value={[view]}
              onValueChange={(values) => {
                // Pressing the shown view again would leave none chosen; keep it.
                const next = values[0]
                if (next !== undefined && isScriptView(next)) setView(next)
              }}
              className="self-start rounded-lg border border-hairline bg-surface p-0.5"
            >
              {SCRIPT_VIEWS.map((option) => (
                <ToggleGroupItem
                  key={option.value}
                  value={option.value}
                  className="h-7 rounded-md px-2.5 text-xs text-ink-soft hover:bg-paper hover:text-ink aria-pressed:bg-ink aria-pressed:text-white aria-pressed:hover:bg-ink aria-pressed:hover:text-white"
                >
                  {option.label}
                </ToggleGroupItem>
              ))}
            </ToggleGroup>
            {view === "read" ? (
              <div className="flex max-w-[65ch] flex-col gap-4 font-serif text-[1.0625rem] leading-relaxed text-ink">
                {scriptParagraphs(
                  script.frames.map((frame) => frame.voiceover)
                ).map((paragraph, index) => (
                  <p key={index}>{paragraph}</p>
                ))}
              </div>
            ) : (
              <>
                {script.prompt_version !== null && (
                  <p className="text-xs text-ink-soft">
                    Written with prompt v{script.prompt_version}
                  </p>
                )}
                {question !== null && (
                  <p className="text-sm text-ink">Answers: {question}</p>
                )}
                <ol aria-labelledby={labelId} className="flex flex-col gap-3">
                  {script.frames.map((frame, index) => (
                    <li
                      key={index}
                      className="flex flex-col gap-1.5 rounded-lg border border-hairline bg-surface px-3.5 py-3"
                    >
                      <span className="text-xs font-medium text-ink-soft">
                        Frame {index + 1}: {frame.title}
                      </span>
                      <p className="text-sm text-ink">{frame.voiceover}</p>
                      <p className="text-xs text-ink-soft">
                        <span className="font-medium">Scene: </span>
                        {frame.scene}
                      </p>
                    </li>
                  ))}
                </ol>
              </>
            )}
          </>
        )}
      </Section>
    </div>
  )
}

function Fact({
  claim,
  sources,
}: {
  claim: ClaimOut
  sources: Map<string, Source>
}) {
  const ids = [
    ...new Set([
      ...claim.quotes.map((quote) => quote.source_id),
      ...claim.source_ids,
    ]),
  ]
  const cited = ids.flatMap((sourceId) => {
    const source = sources.get(sourceId)
    return source === undefined ? [] : [source]
  })

  return (
    <li className="flex flex-col gap-2.5 rounded-lg border border-hairline bg-surface px-3.5 py-3">
      <p className="text-sm text-ink">{claim.text}</p>
      {claim.checked === "unsure" && (
        <div className="flex flex-col items-start gap-1">
          <span className="rounded-md bg-running-tint px-1.5 py-0.5 text-xs font-medium text-running-ink">
            Unsure
          </span>
          {claim.unsure_reason !== null && (
            <p className="text-xs whitespace-pre-line text-ink-soft">
              {claim.unsure_reason}
            </p>
          )}
        </div>
      )}
      {claim.quotes.map((quote, index) => (
        <blockquote
          key={index}
          className="border-l-2 border-hairline-strong pl-3 font-serif text-sm text-ink-soft italic"
        >
          “{quote.text}”
        </blockquote>
      ))}
      {cited.length > 0 && (
        <div className="flex flex-col gap-1 text-xs text-ink-soft">
          <span>{cited.length === 1 ? "Source" : "Sources"}</span>
          <ul className="flex flex-col gap-1">
            {cited.map((source) => (
              <li key={source.id}>
                <SourceLink source={source} />
              </li>
            ))}
          </ul>
        </div>
      )}
    </li>
  )
}

function SourceLink({ source }: { source: Source }) {
  const title = source.title.trim() === "" ? source.url : source.title
  const showPublisher =
    source.publisher.trim() !== "" && source.publisher !== title
  return (
    <span className="flex flex-wrap gap-x-1.5">
      {isWebUrl(source.url) ? (
        <a
          href={source.url}
          target="_blank"
          rel="noopener noreferrer"
          className="font-medium break-words text-ink underline decoration-hairline-strong underline-offset-2 hover:decoration-ink"
        >
          {title}
          <span className="sr-only"> (opens in a new tab)</span>
        </a>
      ) : (
        <span className="font-medium break-words text-ink">{title}</span>
      )}
      {showPublisher && <span>{source.publisher}</span>}
    </span>
  )
}

function RemovedFacts({ removedFacts }: { removedFacts: RemovedFactOut[] }) {
  return (
    <Section title="Removed facts">
      {(labelId) => (
        <ul aria-labelledby={labelId} className="flex flex-col gap-3">
          {removedFacts.map((removed) => (
            <RemovedFact key={removed.id} removed={removed} />
          ))}
        </ul>
      )}
    </Section>
  )
}

function UnsureFact({ unsure }: { unsure: UnsureFactOut }) {
  return (
    <li className="flex flex-col gap-1.5 rounded-lg border border-hairline bg-surface/70 px-3.5 py-3">
      <p className="text-sm text-ink-muted">
        {unsure.fact ?? "The fact's text wasn't kept"}
      </p>
      {unsure.reason !== null && (
        <p className="text-xs whitespace-pre-line text-ink-soft">
          {unsure.reason}
        </p>
      )}
    </li>
  )
}

function RemovedFact({ removed }: { removed: RemovedFactOut }) {
  return (
    <li className="flex flex-col gap-1.5 rounded-lg border border-hairline bg-surface/70 px-3.5 py-3">
      <p className="text-sm text-ink-muted">
        {removed.fact ?? "The fact's text wasn't kept"}
      </p>
      <p className="text-xs font-medium text-failed-ink">
        Removed by {removed.removed_by}
      </p>
      {removed.reason !== null && (
        <p className="text-xs whitespace-pre-line text-ink-soft">
          {removed.reason}
        </p>
      )}
    </li>
  )
}
