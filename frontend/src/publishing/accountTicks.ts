import type { PostAccountOut, PostOut } from "@/api/generated"

import type { PostPlatform } from "./platforms"

type Privacy = PostOut["privacy"]

/** A tick the owner set by hand. */
export type OwnerTick = {
  ticked: boolean
  /**
   * The "video may already be there" warning was on screen when the owner chose. A tick made
   * before the warning doesn't count once it appears, or the video could be posted twice.
   */
  sawWarning: boolean
}

/** The ticks the owner set by hand. A platform that isn't here follows the starting rule. */
export type OwnerTicks = Partial<Record<PostPlatform, OwnerTick>>

/** An account that can be ticked always has a name, which Post sends back exactly as received. */
export type TickableAccount = PostAccountOut & { account_name: string }

/** Whether the video can be sent to this account now: it is connected and doesn't have it yet. */
export function canBeTicked(
  account: PostAccountOut
): account is TickableAccount {
  return (
    account.connection_status !== "not_connected" &&
    account.account_name !== null &&
    account.cannot_post_reason === null &&
    (account.delivery_status === "not_posted" ||
      account.delivery_status === "failed")
  )
}

/**
 * Whether an account starts ticked. Not when the video may already be there, and not Instagram
 * while the video is Unlisted or Private on YouTube, because Instagram posts are always public.
 */
function startsTicked(account: PostAccountOut, privacy: Privacy): boolean {
  if (account.may_already_be_posted) return false
  return account.platform !== "instagram" || privacy === "public"
}

function ownerTickThatCounts(
  account: PostAccountOut,
  ownerTicks: OwnerTicks
): OwnerTick | undefined {
  const ownerTick = ownerTicks[account.platform]
  const madeBeforeWarning =
    ownerTick?.ticked === true &&
    account.may_already_be_posted &&
    !ownerTick.sawWarning
  return madeBeforeWarning ? undefined : ownerTick
}

/** Whether an account shows as ticked: what the owner chose, or else how it starts. */
export function isTicked(
  account: PostAccountOut,
  ownerTicks: OwnerTicks,
  privacy: Privacy
): account is TickableAccount {
  if (!canBeTicked(account)) return false
  return (
    ownerTickThatCounts(account, ownerTicks)?.ticked ??
    startsTicked(account, privacy)
  )
}

/**
 * The owner's ticks after they choose who can see the video. Unlisted and Private take away their
 * tick on Instagram, so it follows the starting rule: unticked now, ticked again by Public. A box
 * they unticked themselves stays unticked, and Public changes nothing they chose.
 */
export function ticksAfterPrivacyChoice(
  ownerTicks: OwnerTicks,
  privacy: Privacy
): OwnerTicks {
  if (privacy === "public" || ownerTicks.instagram?.ticked !== true)
    return ownerTicks
  const remaining: OwnerTicks = { ...ownerTicks }
  delete remaining.instagram
  return remaining
}

/** After a try: a warning seen before it says nothing about how this try ended. */
export function ticksAfterSending(ownerTicks: OwnerTicks): OwnerTicks {
  const after: OwnerTicks = {}
  if (ownerTicks.youtube !== undefined)
    after.youtube = { ...ownerTicks.youtube, sawWarning: false }
  if (ownerTicks.instagram !== undefined)
    after.instagram = { ...ownerTicks.instagram, sawWarning: false }
  return after
}

/**
 * What to keep while the tab is at Google. An account that couldn't be ticked before leaving
 * counts as unticked, so it can't come back ticked without the owner having seen it so.
 */
export function ticksToKeepDuringLogin(
  accounts: PostAccountOut[],
  ownerTicks: OwnerTicks
): OwnerTicks {
  const kept: OwnerTicks = { ...ownerTicks }
  for (const account of accounts) {
    if (!canBeTicked(account))
      kept[account.platform] = { ticked: false, sawWarning: false }
  }
  return kept
}
