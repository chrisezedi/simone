import { LoaderCircle } from "lucide-react"

import type { PostOut } from "@/api/generated"
import { Button } from "@/components/ui/button"

import type { PostToChannel } from "./usePostToChannel"
import { YouTubeLink } from "./YouTubeLink"

type PostToChannelButtonProps = {
  post: PostOut
  postToChannel: PostToChannel
  /** A draft is being written, so there is nothing to approve yet. */
  disabled: boolean
}

/**
 * The end of the review: the button that posts the video, then "Posting to YouTube…", then the
 * link. When the file can't be posted, the reason takes the button's place.
 */
export function PostToChannelButton({
  post,
  postToChannel,
  disabled,
}: PostToChannelButtonProps) {
  if (post.youtube_address !== null)
    return <YouTubeLink address={post.youtube_address} />
  if (post.status === "posting") {
    return (
      <p role="status" className="flex items-center gap-1.5 text-sm text-ink">
        <LoaderCircle
          aria-hidden="true"
          className="size-3.5 motion-safe:animate-spin"
        />
        Posting to YouTube…
      </p>
    )
  }
  if (post.cannot_post_reason !== null)
    return <p className="text-sm text-ink">{post.cannot_post_reason}</p>
  const failure = postToChannel.failure ?? post.posting_failure_reason
  return (
    <div className="flex flex-col items-start gap-2">
      {failure !== null && !postToChannel.sending && (
        <p
          role="alert"
          className="rounded-lg border border-hairline bg-failed-tint px-2.5 py-2 text-sm text-failed-ink"
        >
          {`Not posted. ${failure}`}
        </p>
      )}
      <Button
        type="button"
        disabled={disabled || postToChannel.sending}
        onClick={() => void postToChannel.post()}
      >
        {postToChannel.sending && (
          <LoaderCircle
            aria-hidden="true"
            className="motion-safe:animate-spin"
          />
        )}
        {`Post to ${post.channel_name ?? "YouTube"}`}
      </Button>
    </div>
  )
}
