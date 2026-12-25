import { useState } from "react"

import { videoCoverUrl } from "@/api/madeVideo"
import { cn } from "@/lib/utils"

/**
 * The first picture of the card's video, with the amber edge the videos have while it waits for
 * the owner to post it. Decorative: the topic below names the card. A video with no picture shows
 * nothing.
 */
export function CardCover({
  briefId,
  isReadyToPost,
}: {
  briefId: string
  isReadyToPost: boolean
}) {
  const [hasNoPicture, setHasNoPicture] = useState(false)
  if (hasNoPicture) return null
  return (
    <img
      src={videoCoverUrl(briefId)}
      alt=""
      loading="lazy"
      onError={() => setHasNoPicture(true)}
      className={cn(
        "aspect-video w-full border-b-[3px] bg-desk object-cover",
        isReadyToPost ? "border-amber" : "border-hairline-strong"
      )}
    />
  )
}
