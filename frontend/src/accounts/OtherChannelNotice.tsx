import type { OtherChannelOut, YouTubeAccountOut } from "@/api/generated"

import { AccountActionButton } from "./AccountActionButton"
import { channelShortName } from "./channelNames"
import type { YouTubeActions } from "./useYouTubeActions"

type OtherChannelNoticeProps = {
  youtube: YouTubeAccountOut
  other: OtherChannelOut
  actions: YouTubeActions
  failureId: string | undefined
}

/** A login to a different channel is waiting: keep the saved one, or switch to this one. */
export function OtherChannelNotice({
  youtube,
  other,
  actions,
  failureId,
}: OtherChannelNoticeProps) {
  const waiting = channelShortName(other.title, other.handle)
  const saved = channelShortName(youtube.channel_title, youtube.channel_handle)
  return (
    <div className="flex flex-col items-start gap-2.5 border-t border-hairline pt-3">
      <p className="text-sm text-ink">
        {`You logged in to ${waiting}, but Simone posts to ${saved}`}
      </p>
      <div className="flex flex-wrap gap-2">
        <AccountActionButton
          label="Log in again"
          variant="default"
          workingButtonLabel={actions.workingButtonLabel}
          onPress={(label) => void actions.logIn(label)}
          describedBy={failureId}
        />
        <AccountActionButton
          label="Switch to this channel"
          workingButtonLabel={actions.workingButtonLabel}
          onPress={(label) => void actions.switchChannel(label)}
          describedBy={failureId}
        />
      </div>
    </div>
  )
}
