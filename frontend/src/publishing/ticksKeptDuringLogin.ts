import type { OwnerTick, OwnerTicks } from "./accountTicks"
import { isPostPlatform } from "./platforms"

/**
 * The review's ticks, kept in this tab's session storage while the tab is at Google's login, one
 * entry per video. Storage can be full or refused, so nothing here ever throws.
 */
function storageKey(briefId: string): string {
  return `simone:ticks-during-login:${briefId}`
}

/** Instagram posts are public, so after a login it is never ticked without knowing it was. */
const TICKS_WHEN_UNREADABLE: OwnerTicks = {
  instagram: { ticked: false, sawWarning: false },
}

function isOwnerTick(value: unknown): value is OwnerTick {
  return (
    typeof value === "object" &&
    value !== null &&
    "ticked" in value &&
    typeof value.ticked === "boolean" &&
    "sawWarning" in value &&
    typeof value.sawWarning === "boolean"
  )
}

function isOwnerTicks(value: unknown): value is OwnerTicks {
  if (typeof value !== "object" || value === null || Array.isArray(value))
    return false
  const entries: [string, unknown][] = Object.entries(value)
  return entries.every(
    ([platform, tick]) => isPostPlatform(platform) && isOwnerTick(tick)
  )
}

export function keepTicksDuringLogin(briefId: string, ticks: OwnerTicks): void {
  // First, so that when the new ticks can't be written an older trip's never come back instead.
  forgetKeptTicks(briefId)
  try {
    window.sessionStorage.setItem(storageKey(briefId), JSON.stringify(ticks))
  } catch {
    // Not kept: Instagram then comes back unticked.
  }
}

/** The ticks as they were before the login. Changes nothing, so it is safe while rendering. */
export function readKeptTicks(briefId: string): OwnerTicks {
  try {
    const stored = window.sessionStorage.getItem(storageKey(briefId))
    const ticks: unknown = stored === null ? null : JSON.parse(stored)
    return isOwnerTicks(ticks) ? ticks : TICKS_WHEN_UNREADABLE
  } catch {
    return TICKS_WHEN_UNREADABLE
  }
}

/** Whether the tab left this video's review for a login and its ticks were never taken back. */
export function hasKeptTicks(briefId: string): boolean {
  try {
    return window.sessionStorage.getItem(storageKey(briefId)) !== null
  } catch {
    return false
  }
}

export function forgetKeptTicks(briefId: string): void {
  try {
    window.sessionStorage.removeItem(storageKey(briefId))
  } catch {
    // Storage is refused, so nothing was kept either.
  }
}
