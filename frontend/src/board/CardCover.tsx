import { useState } from "react"

import { videoCoverUrl } from "@/api/madeVideo"

/**
 * The first picture of the card's video. Decorative: the topic below names the card. A video with
 * no picture shows nothing.
 */
export function CardCover({ briefId }: { briefId: string }) {
  const [hasNoPicture, setHasNoPicture] = useState(false)
  if (hasNoPicture) return null
  return (
    <img
      src={videoCoverUrl(briefId)}
      alt=""
      loading="lazy"
      onError={() => setHasNoPicture(true)}
      className="mx-3.5 mt-3.5 aspect-video rounded-md bg-quiet-grey-strong object-cover"
    />
  )
}
