import { LoaderCircle } from "lucide-react"

import { Button } from "@/components/ui/button"

import { PublishNoticeLine } from "./PublishNoticeLine"
import { usePublishFlowFromBoard } from "./usePublishFlowFromBoard"

/**
 * Publish, on a finished video's panel. Simone checks the Google login, then the review panel
 * opens (or Google's login does). What went wrong is said under it; what the login came back with
 * is said at the top of the panel instead (see `NoticePlacement`).
 */
export function PublishButton({ briefId }: { briefId: string }) {
  const { checkingBriefId, notice, publish } = usePublishFlowFromBoard()
  const checking = checkingBriefId !== null
  const thisVideoNotice =
    notice?.briefId === briefId && notice.placement === "next_to_publish_button"
      ? notice
      : null

  return (
    <div className="flex flex-col items-start gap-1.5">
      <Button
        type="button"
        variant="outline"
        size="sm"
        data-publish-button
        disabled={checking}
        onClick={() => void publish(briefId)}
      >
        {checkingBriefId === briefId && (
          <LoaderCircle
            aria-hidden="true"
            className="motion-safe:animate-spin"
          />
        )}
        Publish
      </Button>
      {thisVideoNotice !== null && (
        <PublishNoticeLine notice={thisVideoNotice} />
      )}
    </div>
  )
}
