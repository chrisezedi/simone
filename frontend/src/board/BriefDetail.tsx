import { useQuery, useQueryClient } from "@tanstack/react-query"
import { useEffect, useId, type ReactNode } from "react"

import type {
  BriefDocOut,
  ClaimOut,
  RemovedFactOut,
  ScriptOut,
  Source,
} from "@/api/generated"
import { Button } from "@/components/ui/button"
import { Skeleton } from "@/components/ui/skeleton"

import { briefQueryKey, briefQueryOptions } from "./briefQuery"
import { angleShown, firstAngleLine, isActiveState } from "./cardDisplay"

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
 * state: the card changed while the panel was open (e.g. "Writing script…" → "Script ready"),
 * or the panel was closed and is reopened after it changed. So the panel never shows a script
 * the card has outgrown.
 */
function useRefetchWhenCardChanges(
  id: string,
  cardState: string,
  stateWhenBriefWasRead: string | undefined
) {
  const queryClient = useQueryClient()
  useEffect(() => {
    if (stateWhenBriefWasRead === undefined) return
    if (stateWhenBriefWasRead === cardState) return
    void queryClient.invalidateQueries({ queryKey: briefQueryKey(id) })
  }, [queryClient, id, cardState, stateWhenBriefWasRead])
}

/**
 * A passed brief, read from `GET /briefs/{id}`, and its script once there is one. Every string
 * from the API is rendered as text by React; none of it is markup.
 */
export function BriefDetail({
  id,
  cardState,
}: {
  id: string
  /** The card's state on the board: the brief is refetched while active and when it changes. */
  cardState: string
}) {
  const brief = useQuery(briefQueryOptions(id, isActiveState(cardState)))
  useRefetchWhenCardChanges(id, cardState, brief.data?.card.state)

  if (brief.data !== undefined) {
    const script = brief.data.script
    return (
      <>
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
        {script !== null && script.frames.length > 0 && (
          <ScriptFrames
            script={script}
            question={brief.data.brief?.angle_question ?? null}
          />
        )}
      </>
    )
  }
  if (brief.isError && !brief.isFetching) {
    return (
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
    )
  }
  return <BriefSkeleton />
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
      {doc.answer !== null && (
        <Section title="Answer">
          <p className="text-[0.9375rem] leading-relaxed text-ink">
            {doc.answer.text}
          </p>
        </Section>
      )}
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
      {removedFacts.length > 0 && (
        <Section title="Removed facts">
          {(labelId) => (
            <ul aria-labelledby={labelId} className="flex flex-col gap-3">
              {removedFacts.map((removed) => (
                <RemovedFact key={removed.id} removed={removed} />
              ))}
            </ul>
          )}
        </Section>
      )}
    </div>
  )
}

/**
 * The written script, frame by frame: what is said, then what is seen. A brief made angle first
 * names the question its script answers above the frames; an old brief's script shows nothing
 * extra.
 */
function ScriptFrames({
  script,
  question,
}: {
  script: ScriptOut
  /** The brief's angle question; `null` for an old brief. */
  question: string | null
}) {
  return (
    <div className="flex flex-col gap-2.5 border-t border-hairline px-4 pt-5 pb-8">
      <Section title="Script">
        {(labelId) => (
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
      </Section>
    </div>
  )
}

function Section({
  title,
  children,
}: {
  title: string
  /** The content, or a function given the heading's id (for a list labelled by it). */
  children: ReactNode | ((labelId: string) => ReactNode)
}) {
  const labelId = useId()
  return (
    <section className="flex flex-col gap-2.5">
      <h3
        id={labelId}
        className="font-serif text-base leading-snug font-medium text-ink"
      >
        {title}
      </h3>
      {typeof children === "function" ? children(labelId) : children}
    </section>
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
