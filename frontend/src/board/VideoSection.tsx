import { Download, FolderOpen, LoaderCircle } from "lucide-react"
import { useRef, useState } from "react"

import type { CardDeliveryOut, CreditLineOut, VideoOut } from "@/api/generated"
import {
  postShowInFolder,
  videoDownloadUrl,
  videoFileUrl,
} from "@/api/madeVideo"
import { Button, buttonVariants } from "@/components/ui/button"

import { isWebUrl } from "./BriefDetail"
import { DeliveryLines } from "@/publishing/DeliveryLine"
import { isOnEveryPlatform } from "@/publishing/platforms"
import { PublishButton } from "@/publishing/PublishButton"

import { Section } from "./PanelSection"

/** "$1.30": dollars to the cent. */
function dollars(amount: number): string {
  return `$${amount.toFixed(2)}`
}

/**
 * "Cost $1.30 (Anthropic credit $1.20, OpenRouter $0.10)", the total across every try; "Cost so
 * far ..." for a video that isn't finished.
 */
export function costLine(video: VideoOut, soFar = false): string {
  const anthropic = dollars(video.cost_anthropic_usd)
  const openRouter = dollars(video.cost_openrouter_usd)
  const label = soFar ? "Cost so far" : "Cost"
  return `${label} ${dollars(video.cost_usd)} (Anthropic credit ${anthropic}, OpenRouter ${openRouter})`
}

/** Why the panel can't play the video, followed by where its file is. */
const FILE_PROBLEM: Record<Exclude<VideoOut["file_state"], "ready">, string> = {
  missing: "The video file was moved or deleted",
  cannot_open: "Simone isn't allowed to open the video file",
}

/**
 * A made video at the top of the panel: the player with Download and Show in folder (or, when
 * the file can't be played, why and where it is), what it cost, the part-name labels to check,
 * notes and credits.
 */
export function VideoSection({
  briefId,
  topic,
  video,
  deliveries,
}: {
  briefId: string
  topic: string
  video: VideoOut
  /** Every platform the video was sent to, from the card, which is kept up to date. */
  deliveries: CardDeliveryOut[]
}) {
  return (
    <div className="flex flex-col gap-5 border-t border-hairline px-4 pt-5 pb-8">
      <Section title="Video">
        {video.file_state === "ready" ? (
          <>
            <video
              aria-label={`Video: ${topic}`}
              src={videoFileUrl(briefId)}
              controls
              preload="metadata"
              className="aspect-[9/16] max-h-[70vh] w-auto self-start rounded-lg bg-black"
            />
            <div className="flex flex-wrap items-start gap-2">
              {/* The API names the file after the topic (Content-Disposition). */}
              <a
                href={videoDownloadUrl(briefId)}
                download
                className={buttonVariants({ variant: "outline", size: "sm" })}
              >
                <Download aria-hidden="true" />
                Download
              </a>
              {video.can_show_in_folder && (
                <ShowInFolderButton briefId={briefId} />
              )}
            </div>
          </>
        ) : (
          <p className="text-sm break-words text-ink">
            {FILE_PROBLEM[video.file_state]}: {video.video_path}
          </p>
        )}
        <p className="text-sm text-ink-soft">{costLine(video)}</p>
        <DeliveryLines deliveries={deliveries} />
        {/* Also when the file was moved: the review panel says so beside each account. */}
        {!isOnEveryPlatform(deliveries) && <PublishButton briefId={briefId} />}
      </Section>
      {video.part_names.length > 0 && (
        <Section title="Part-name labels">
          {(labelId) => (
            <ul
              aria-labelledby={labelId}
              className="flex flex-wrap gap-1.5 text-sm text-ink"
            >
              {video.part_names.map((name) => (
                <li
                  key={name}
                  className="rounded-md border border-hairline bg-surface px-2 py-0.5"
                >
                  {name}
                </li>
              ))}
            </ul>
          )}
        </Section>
      )}
      {video.notes.length > 0 && (
        <Section title="Notes">
          {(labelId) => (
            <ul
              aria-labelledby={labelId}
              className="flex list-disc flex-col gap-1.5 pl-5 text-sm text-ink marker:text-ink-soft"
            >
              {video.notes.map((note) => (
                <li key={note}>{note}</li>
              ))}
            </ul>
          )}
        </Section>
      )}
      {video.credits.length > 0 && (
        <Section title="Credits">
          {(labelId) => (
            <ul
              aria-labelledby={labelId}
              className="flex flex-col gap-1.5 text-sm text-ink"
            >
              {video.credits.map((credit, index) => (
                <CreditLine key={index} credit={credit} />
              ))}
            </ul>
          )}
        </Section>
      )}
    </div>
  )
}

function CreditLine({ credit }: { credit: CreditLineOut }) {
  return (
    <li className="break-words">
      {credit.text}
      {credit.source_url !== null && isWebUrl(credit.source_url) && (
        <>
          {" "}
          <CreditLink href={credit.source_url}>Source</CreditLink>
        </>
      )}
      {credit.licence_url !== null && isWebUrl(credit.licence_url) && (
        <>
          {" "}
          <CreditLink href={credit.licence_url}>Licence</CreditLink>
        </>
      )}
    </li>
  )
}

function CreditLink({ href, children }: { href: string; children: string }) {
  return (
    <a
      href={href}
      target="_blank"
      rel="noreferrer"
      className="text-xs text-ink-soft underline underline-offset-2"
    >
      {children}
    </a>
  )
}

/** Opens Finder with the video selected; what went wrong is shown under it. */
function ShowInFolderButton({ briefId }: { briefId: string }) {
  const [failure, setFailure] = useState<string | null>(null)
  const [sending, setSending] = useState(false)
  // Set synchronously, so a double click opens Finder once.
  const lock = useRef(false)

  async function press() {
    if (lock.current) return
    lock.current = true
    setSending(true)
    setFailure(null)
    try {
      await postShowInFolder(briefId)
    } catch (error) {
      setFailure(error instanceof Error ? error.message : String(error))
    } finally {
      lock.current = false
      setSending(false)
    }
  }

  return (
    <div className="flex flex-col items-start gap-1.5">
      <Button
        type="button"
        variant="outline"
        size="sm"
        disabled={sending}
        onClick={() => void press()}
      >
        {sending ? (
          <LoaderCircle
            aria-hidden="true"
            className="motion-safe:animate-spin"
          />
        ) : (
          <FolderOpen aria-hidden="true" />
        )}
        Show in folder
      </Button>
      {failure !== null && (
        <p role="alert" className="text-xs text-failed-ink">
          {failure}
        </p>
      )}
    </div>
  )
}
