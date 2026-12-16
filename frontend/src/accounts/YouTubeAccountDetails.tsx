import { useId, type RefObject } from "react"

import type { YouTubeAccountOut } from "@/api/generated"
import { weekdayAndDate } from "@/board/time"

import { AccountActionButton } from "./AccountActionButton"
import { channelWithHandle } from "./channelNames"
import { OtherChannelNotice } from "./OtherChannelNotice"
import type { LoginSentence } from "./useLoginSentence"
import { useYouTubeActions, type YouTubeActions } from "./useYouTubeActions"

type YouTubeAccountDetailsProps = {
  youtube: YouTubeAccountOut
  sendTabTo: (address: string) => void
  /** Where the page's status sentence is replaced after an action. */
  sayInStatusRegion: (sentence: LoginSentence | null) => void
  /** Where keyboard focus goes when the button that was pressed goes away. */
  headingToFocus: RefObject<HTMLHeadingElement | null>
}

function keysMissingSentence(missing: string[]): string {
  return `Add ${missing.join(" and ")} to .env, then restart Simone.`
}

/** The row's words for each state, and "Reconnect by <day>" when the login ends soon. */
function statusLines(youtube: YouTubeAccountOut): string[] {
  const channel = channelWithHandle(
    youtube.channel_title,
    youtube.channel_handle
  )
  switch (youtube.state) {
    case "keys_missing":
      return [keysMissingSentence(youtube.missing_settings)]
    case "not_connected":
      return ["Not connected"]
    case "login_ran_out":
      return [`Login ran out for ${channel}`]
    case "connected": {
      const lines = [`Connected as ${channel}`]
      if (youtube.reconnect_soon && youtube.login_expires_at !== null) {
        lines.push(`Reconnect by ${weekdayAndDate(youtube.login_expires_at)}`)
      }
      return lines
    }
  }
}

type ButtonsProps = {
  youtube: YouTubeAccountOut
  actions: YouTubeActions
  failureId: string | undefined
}

/** The buttons the state offers: Connect, or Reconnect (when needed) and Disconnect. */
function StateButtons({ youtube, actions, failureId }: ButtonsProps) {
  const logIn = (label: string) => void actions.logIn(label)
  if (youtube.state === "not_connected") {
    return (
      <AccountActionButton
        label="Connect"
        variant="default"
        workingButtonLabel={actions.workingButtonLabel}
        onPress={logIn}
        describedBy={failureId}
      />
    )
  }
  if (youtube.state === "keys_missing") return null
  // While another channel waits, its notice offers "Log in again", which does the same.
  const needsReconnect =
    youtube.other_channel === null &&
    (youtube.state === "login_ran_out" || youtube.reconnect_soon)
  return (
    <>
      {needsReconnect && (
        <AccountActionButton
          label="Reconnect"
          variant="default"
          workingButtonLabel={actions.workingButtonLabel}
          onPress={logIn}
          describedBy={failureId}
        />
      )}
      <AccountActionButton
        label="Disconnect"
        workingButtonLabel={actions.workingButtonLabel}
        onPress={(label) => void actions.disconnect(label)}
        describedBy={failureId}
      />
    </>
  )
}

/** What the YouTube row holds: what is connected, what it needs, and the buttons for it. */
export function YouTubeAccountDetails({
  youtube,
  sendTabTo,
  sayInStatusRegion,
  headingToFocus,
}: YouTubeAccountDetailsProps) {
  const actions = useYouTubeActions(
    sendTabTo,
    sayInStatusRegion,
    headingToFocus
  )
  const failureId = useId()
  const describedBy = actions.failure === null ? undefined : failureId

  return (
    <>
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div className="flex flex-col gap-0.5">
          {statusLines(youtube).map((line) => (
            <p key={line} className="text-sm text-ink">
              {line}
            </p>
          ))}
        </div>
        <div className="flex flex-wrap gap-2">
          <StateButtons
            youtube={youtube}
            actions={actions}
            failureId={describedBy}
          />
        </div>
      </div>
      {youtube.other_channel !== null && (
        <OtherChannelNotice
          youtube={youtube}
          other={youtube.other_channel}
          actions={actions}
          failureId={describedBy}
        />
      )}
      {actions.failure !== null && (
        <p id={failureId} role="alert" className="text-xs text-failed-ink">
          {actions.failure}
        </p>
      )}
    </>
  )
}
