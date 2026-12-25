import type { PostAccountOut } from "@/api/generated"

/** Somewhere a post can go. */
export type PostPlatform = PostAccountOut["platform"]

/** Each platform's name on screen. A new platform in the API must be named here to compile. */
const PLATFORM_NAMES: Record<PostPlatform, string> = {
  youtube: "YouTube",
  instagram: "Instagram",
}

export function isPostPlatform(value: string): value is PostPlatform {
  return Object.hasOwn(PLATFORM_NAMES, value)
}

export function platformName(platform: PostPlatform): string {
  return PLATFORM_NAMES[platform]
}

/**
 * Whether every platform Simone posts to has the video. A card lists only the platforms the video
 * was sent to, so the full list of platforms has to come from here.
 */
export function isOnEveryPlatform(
  deliveries: ReadonlyArray<{ platform: string; status: string }>
): boolean {
  return Object.keys(PLATFORM_NAMES).every((platform) =>
    deliveries.some(
      (delivery) =>
        delivery.platform === platform && delivery.status === "posted"
    )
  )
}
