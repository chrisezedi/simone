import { useState } from "react"

import type { PostAccountOut, PostOut } from "@/api/generated"

import {
  isTicked,
  ticksAfterPrivacyChoice,
  ticksAfterSending,
  ticksToKeepDuringLogin,
  type OwnerTicks,
  type TickableAccount,
} from "./accountTicks"

export type AccountTicks = {
  /** The accounts Post sends to now, in the order shown. */
  tickedAccounts: TickableAccount[]
  isTicked: (account: PostAccountOut) => boolean
  setTicked: (account: PostAccountOut, ticked: boolean) => void
  /** The owner chose who can see the video on YouTube, which can untick or re-tick Instagram. */
  followPrivacyChoice: (privacy: PostOut["privacy"]) => void
  /** A try was started, so ticks made knowing about an earlier try don't cover its result. */
  settleAfterSending: () => void
  toKeepDuringLogin: () => OwnerTicks
}

/**
 * Which accounts are ticked. Only the owner's own choices are stored; the rest is worked out from
 * the post each time it is read, so a refresh never undoes a choice and never ticks an account
 * that already has the video.
 */
export function useAccountTicks(
  accounts: PostAccountOut[],
  privacy: PostOut["privacy"],
  startingTicks: OwnerTicks
): AccountTicks {
  const [ownerTicks, setOwnerTicks] = useState<OwnerTicks>(startingTicks)
  return {
    tickedAccounts: accounts.filter((account) =>
      isTicked(account, ownerTicks, privacy)
    ),
    isTicked: (account) => isTicked(account, ownerTicks, privacy),
    setTicked: (account, ticked) =>
      setOwnerTicks((current) => ({
        ...current,
        [account.platform]: {
          ticked,
          sawWarning: account.may_already_be_posted,
        },
      })),
    followPrivacyChoice: (chosen) =>
      setOwnerTicks((current) => ticksAfterPrivacyChoice(current, chosen)),
    settleAfterSending: () => setOwnerTicks(ticksAfterSending),
    toKeepDuringLogin: () => ticksToKeepDuringLogin(accounts, ownerTicks),
  }
}
