import { LoaderCircle } from "lucide-react"

import type { CardDeliveryOut } from "@/api/generated"
import { cn } from "@/lib/utils"

import { platformName, type PostPlatform } from "./platforms"

type DeliveryLineProps = {
  delivery: CardDeliveryOut
  /** The review says it to screen readers as it changes; the board, with many cards, doesn't. */
  announced?: boolean
}

/** How sending the video to one platform went: on its way, its link, or why it isn't there. */
export function DeliveryLine({
  delivery,
  announced = false,
}: DeliveryLineProps) {
  const name = platformName(delivery.platform)
  if (delivery.status === "posted")
    return (
      <PostedVideo platform={delivery.platform} address={delivery.address} />
    )
  if (delivery.status === "posting")
    return (
      <p
        role={announced ? "status" : undefined}
        className="flex items-center gap-1.5 text-sm text-ink"
      >
        <LoaderCircle
          aria-hidden="true"
          className="size-3.5 text-progress motion-safe:animate-spin"
        />
        {`Posting to ${name}…`}
      </p>
    )
  return (
    <p
      role={announced ? "alert" : undefined}
      className="text-sm break-words text-failed-ink"
    >
      {[`Not posted to ${name}.`, delivery.failure_reason]
        .filter((part) => part !== null)
        .join(" ")}
    </p>
  )
}

/** One line for each platform the video was sent to; nothing when it was never sent. */
export function DeliveryLines({
  deliveries,
  className,
}: {
  deliveries: CardDeliveryOut[]
  className?: string
}) {
  if (deliveries.length === 0) return null
  return (
    <div className={cn("flex flex-col items-start gap-1.5", className)}>
      {deliveries.map((delivery) => (
        <DeliveryLine key={delivery.platform} delivery={delivery} />
      ))}
    </div>
  )
}

/** "YouTube ✓", linked to the posted video (in a new tab) when its address is known. */
function PostedVideo({
  platform,
  address,
}: {
  platform: PostPlatform
  address: string | null
}) {
  const nameAndTick = (
    <>
      {platformName(platform)} <span aria-hidden="true">✓</span>
    </>
  )
  if (address === null)
    return (
      <p className="text-sm font-medium text-brand-ink">
        {nameAndTick}
        <span className="sr-only">(posted)</span>
      </p>
    )
  return (
    <a
      href={address}
      target="_blank"
      rel="noreferrer"
      className="inline-flex items-center gap-1 text-sm font-medium text-brand-ink underline underline-offset-2"
    >
      {nameAndTick}
      <span className="sr-only">(opens the video in a new tab)</span>
    </a>
  )
}
