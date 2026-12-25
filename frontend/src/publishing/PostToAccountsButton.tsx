import { LoaderCircle } from "lucide-react"
import { useId } from "react"

import { Button } from "@/components/ui/button"

import { PublishNoticeLine } from "./PublishNoticeLine"
import type { PostToAccounts } from "./usePostToAccounts"

type PostToAccountsButtonProps = {
  postToAccounts: PostToAccounts
  disabled: boolean
  /** Why the button is off, when nothing else on screen says so. */
  whyOff: string | null
  /** The owner has just come back from Google's login, which posts nothing by itself. */
  justLoggedIn: boolean
  /** The video was never sent to any account, so "nothing has been posted" is certainly true. */
  neverSentAnywhere: boolean
}

const LOGGED_IN_NOTICE = {
  text: "You're logged in to YouTube. Nothing has been posted yet: press Post when you're ready.",
  isProblem: false,
}
/** After an earlier try: the video may be on another account already. */
const LOGGED_IN_AFTER_EARLIER_TRY_NOTICE = {
  text: "You're logged in to YouTube. Press Post when you're ready.",
  isProblem: false,
}

/** The end of the review: one button that posts to every ticked account. */
export function PostToAccountsButton({
  postToAccounts,
  disabled,
  whyOff,
  justLoggedIn,
  neverSentAnywhere,
}: PostToAccountsButtonProps) {
  const whyOffId = useId()
  const { failure, sending, wasPressed, post } = postToAccounts
  return (
    <div className="flex flex-col items-start gap-2">
      {failure !== null && !sending && (
        <p
          role="alert"
          className="rounded-lg border border-hairline bg-failed-tint px-2.5 py-2 text-sm text-failed-ink"
        >
          {`Not posted. ${failure}`}
        </p>
      )}
      {justLoggedIn && !wasPressed && (
        <PublishNoticeLine
          notice={
            neverSentAnywhere
              ? LOGGED_IN_NOTICE
              : LOGGED_IN_AFTER_EARLIER_TRY_NOTICE
          }
        />
      )}
      <Button
        type="button"
        disabled={disabled || sending}
        aria-describedby={whyOff === null ? undefined : whyOffId}
        onClick={() => void post()}
      >
        {sending && (
          <LoaderCircle
            aria-hidden="true"
            className="motion-safe:animate-spin"
          />
        )}
        Post
      </Button>
      {/* Always there, so the reason is announced when it appears. */}
      <p
        id={whyOffId}
        aria-live="polite"
        className="text-xs text-ink-soft empty:hidden"
      >
        {whyOff}
      </p>
    </div>
  )
}
