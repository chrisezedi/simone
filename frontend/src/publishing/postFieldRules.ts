import type { PostPlatform } from "./platforms"

/** The limits Simone's server saves text under, which are YouTube's (title 100, description 5,000). */
export const TITLE_LIMIT = 100
export const DESCRIPTION_LIMIT = 5000
/** Instagram takes less. It counts only when Instagram is ticked, and never stops a save. */
export const INSTAGRAM_DESCRIPTION_LIMIT = 2200

/** The blank line Simone puts between the description and the credits line. */
const BLANK_LINE_BEFORE_CREDITS_LENGTH = 2

/**
 * Characters as Simone counts them (Python counts code points), so an emoji is one, not two.
 */
export function characterCount(text: string): number {
  return [...text].length
}

/** What counts towards the description's limit: the text plus the credits line under it. */
export function descriptionCount(
  description: string,
  creditsLine: string | null
): number {
  const credits =
    creditsLine === null || creditsLine === ""
      ? 0
      : BLANK_LINE_BEFORE_CREDITS_LENGTH + characterCount(creditsLine)
  return characterCount(description) + credits
}

function holdsAngleBracket(text: string): boolean {
  return text.includes("<") || text.includes(">")
}

export function isEmptyTitle(title: string): boolean {
  return title.trim() === ""
}

/** Why the title can't be sent to Simone (the server would refuse it), or `null` when it can. */
export function titleProblem(title: string): string | null {
  if (isEmptyTitle(title)) return "The title can't be empty."
  if (characterCount(title) > TITLE_LIMIT)
    return `The title can be at most ${TITLE_LIMIT} characters.`
  if (holdsAngleBracket(title)) return "The title can't contain < or >."
  return null
}

/** Why the description can't be sent to Simone, or `null` when it can. */
export function descriptionProblem(
  description: string,
  creditsLine: string | null
): string | null {
  if (descriptionCount(description, creditsLine) > DESCRIPTION_LIMIT) {
    const limit = DESCRIPTION_LIMIT.toLocaleString("en-US")
    return creditsLine === null || creditsLine === ""
      ? `The description can be at most ${limit} characters.`
      : `The description and the credits line under it can be at most ${limit} characters together.`
  }
  if (holdsAngleBracket(description))
    return "The description can't contain < or >."
  return null
}

/** The longest description the ticked accounts take, credits line included. */
export function descriptionLimitFor(
  tickedPlatforms: readonly PostPlatform[]
): number {
  return tickedPlatforms.includes("instagram")
    ? INSTAGRAM_DESCRIPTION_LIMIT
    : DESCRIPTION_LIMIT
}

function descriptionProblemForInstagram(
  description: string,
  creditsLine: string | null
): string | null {
  if (descriptionCount(description, creditsLine) <= INSTAGRAM_DESCRIPTION_LIMIT)
    return null
  const limit = INSTAGRAM_DESCRIPTION_LIMIT.toLocaleString("en-US")
  return creditsLine === null || creditsLine === ""
    ? `For Instagram, the description can be at most ${limit} characters. Shorten it, or untick Instagram.`
    : `For Instagram, the description and the credits line under it can be at most ${limit} characters together. Shorten it, or untick Instagram.`
}

/** Why this text can't be posted to the ticked accounts, or `null` when it can. */
export function reasonNotToPost(
  text: { title: string; description: string },
  creditsLine: string | null,
  tickedPlatforms: readonly PostPlatform[]
): string | null {
  if (tickedPlatforms.length === 0) return "Tick at least one account to post."
  const titleIsLeftOut =
    isEmptyTitle(text.title) && !tickedPlatforms.includes("youtube")
  return (
    (titleIsLeftOut ? null : titleProblem(text.title)) ??
    (tickedPlatforms.includes("instagram")
      ? descriptionProblemForInstagram(text.description, creditsLine)
      : null) ??
    descriptionProblem(text.description, creditsLine)
  )
}
